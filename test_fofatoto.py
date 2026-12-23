#!/usr/bin/env python3
"""fofatoto 单元测试 — 仅标准库 unittest，覆盖纯函数与关键路径。

运行: python -m unittest test_fofatoto -v
（在本文件所在目录执行；不发起任何真实网络请求，FOFA API 通过
monkeypatch urlopen 模拟。）
"""

from __future__ import annotations

import base64
import hashlib
import io
import ipaddress
import json
import os
import re
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import fofatoto


def _isolated_export_manager():
    return mock.patch.object(fofatoto, "_export_manager", fofatoto._ExportTaskManager())


def _isolated_account_cache():
    """独立的缓存和保护限额，离开测试或子用例时恢复原实例。"""
    return mock.patch.object(fofatoto, "_account_cache", fofatoto._AccountInfoCache())


def _outbound_url(value) -> str:
    """提取 urlopen 收到的 URL；生产请求使用带 User-Agent 的 Request。"""
    return value.full_url if isinstance(value, urllib.request.Request) else value


def make_result(**kwargs) -> fofatoto.FofaResult:
    return fofatoto.FofaResult(**kwargs)


class FakeResponse:
    def __init__(self, payload: dict):
        self._payload = payload

    def read(self) -> bytes:
        return json.dumps(self._payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FieldConstantsTest(unittest.TestCase):
    """字段清单单一来源（ALL_FIELD_NAMES/KNOWN_FIELDS/CUSTOM_FIELDS）"""

    def test_all_field_names_matches_dataclass(self):
        expected = [
            n for n in fofatoto.FofaResult.__dataclass_fields__ if n != "_extra"
        ]
        self.assertEqual(fofatoto.ALL_FIELD_NAMES, expected)
        self.assertEqual(fofatoto.ALL_FIELD_NAMES[0], "host")
        self.assertEqual(len(fofatoto.ALL_FIELD_NAMES), 28)

    def test_known_fields_is_frozenset(self):
        self.assertIsInstance(fofatoto.KNOWN_FIELDS, frozenset)
        self.assertEqual(fofatoto.KNOWN_FIELDS, frozenset(fofatoto.ALL_FIELD_NAMES))
        self.assertEqual(fofatoto.CUSTOM_FIELDS, frozenset({"url"}))

    def test_web_categories_validation_catches_drift(self):
        import copy

        saved = copy.deepcopy(fofatoto.WEB_FIELD_CATEGORIES)
        try:
            fofatoto.WEB_FIELD_CATEGORIES.append({"name": "x", "fields": ["bogus"]})
            with self.assertRaises(ValueError):
                fofatoto._validate_web_field_categories()
        finally:
            fofatoto.WEB_FIELD_CATEGORIES[:] = saved

    def test_aggregate_field_validation_catches_drift(self):
        import copy

        saved_cats = copy.deepcopy(fofatoto.AGGREGATE_FIELD_CATEGORIES)
        saved_map = dict(fofatoto.AGGREGATE_FIELD_MAP)
        try:
            fofatoto.AGGREGATE_FIELD_CATEGORIES.append({"name": "x", "fields": ["bogus"]})
            with self.assertRaises(ValueError):
                fofatoto._validate_web_field_categories()
            fofatoto.AGGREGATE_FIELD_CATEGORIES[:] = saved_cats

            fofatoto.AGGREGATE_FIELD_MAP["bogus"] = ("ip", "ip")
            with self.assertRaises(ValueError):
                fofatoto._validate_web_field_categories()
            fofatoto.AGGREGATE_FIELD_MAP.clear()
            fofatoto.AGGREGATE_FIELD_MAP.update(saved_map)

            fofatoto.AGGREGATE_FIELD_MAP["ip"] = ("", "")
            with self.assertRaises(ValueError):
                fofatoto._validate_web_field_categories()
            fofatoto.AGGREGATE_FIELD_MAP.clear()
            fofatoto.AGGREGATE_FIELD_MAP.update(saved_map)

            fofatoto.AGGREGATE_FIELD_MAP["ip"] = ("not_a_fofa_field", "ip")
            with self.assertRaises(ValueError):
                fofatoto._validate_web_field_categories()
            fofatoto.AGGREGATE_FIELD_MAP.clear()
            fofatoto.AGGREGATE_FIELD_MAP.update(saved_map)

            fofatoto.AGGREGATE_FIELD_MAP["ip"] = ("ip", "not_a_hunter_field")
            with self.assertRaises(ValueError):
                fofatoto._validate_web_field_categories()
        finally:
            fofatoto.AGGREGATE_FIELD_CATEGORIES[:] = saved_cats
            fofatoto.AGGREGATE_FIELD_MAP.clear()
            fofatoto.AGGREGATE_FIELD_MAP.update(saved_map)


class FieldHelpersTest(unittest.TestCase):
    def test_field_names(self):
        self.assertEqual(fofatoto._field_names("a, b,,c"), ["a", "b", "c"])
        self.assertEqual(fofatoto._field_names(""), [])

    def test_append_missing_fields(self):
        self.assertEqual(
            fofatoto._append_missing_fields("ip", ["host", "ip"]), "ip,host"
        )
        self.assertEqual(fofatoto._append_missing_fields("", ["host"]), "host")
        self.assertEqual(fofatoto._append_missing_fields("host,ip", ["ip"]), "host,ip")

    def test_api_fields_strips_url_and_backfills(self):
        self.assertEqual(
            fofatoto._api_fields("url,ip"), "ip,host,port,protocol"
        )
        # 已含所需字段时只剥离 url
        self.assertEqual(
            fofatoto._api_fields("ip,port,url,host,protocol"),
            "ip,port,host,protocol",
        )

    def test_api_fields_noop_without_url(self):
        self.assertEqual(fofatoto._api_fields("ip,port"), "ip,port")

    def test_infer_domain_from_host(self):
        self.assertEqual(fofatoto._infer_domain_from_host("baidu.com"), "baidu.com")
        self.assertEqual(fofatoto._infer_domain_from_host("www.a.com:8080"), "www.a.com")
        self.assertEqual(fofatoto._infer_domain_from_host("https://x.y.com/path"), "x.y.com")
        self.assertEqual(fofatoto._infer_domain_from_host("1.2.3.4"), "")
        self.assertEqual(fofatoto._infer_domain_from_host("1.2.3.4:443"), "")
        self.assertEqual(fofatoto._infer_domain_from_host("httpbin.org:8443"), "httpbin.org")


class RelayDetectTest(unittest.TestCase):
    def test_standard_fofa_returns_empty(self):
        self.assertEqual(fofatoto._detect_relay_info_api("https://fofa.info", "k"), "")

    def test_relay_domain_match(self):
        self.assertEqual(
            fofatoto._detect_relay_info_api("https://fafaapi.info", "k"),
            "https://fafaapi.info/fofaapi/v1/validate-key?key=k",
        )

    def test_relay_subdomain_suffix_match(self):
        self.assertEqual(
            fofatoto._detect_relay_info_api("https://api.fafaapi.info/", "k"),
            "https://api.fafaapi.info/fofaapi/v1/validate-key?key=k",
        )

    def test_relay_key_url_encoded(self):
        url = fofatoto._detect_relay_info_api("https://fafaapi.info", "a+b=c")
        self.assertIn("key=a%2Bb%3Dc", url)


class BuildUrlTest(unittest.TestCase):
    def test_empty_host(self):
        self.assertEqual(fofatoto.build_url(make_result()), "")

    def test_http_prefix_passthrough(self):
        self.assertEqual(
            fofatoto.build_url(make_result(host="http://x.com")), "http://x.com"
        )
        self.assertEqual(
            fofatoto.build_url(make_result(host="HTTPS://x.com")), "HTTPS://x.com"
        )
        self.assertEqual(
            fofatoto.build_url(make_result(host="httpbin.org", port="443")),
            "https://httpbin.org",
        )

    def test_default_port_omitted(self):
        r = make_result(host="1.2.3.4", port="80", protocol="http")
        self.assertEqual(fofatoto.build_url(r), "http://1.2.3.4")

    def test_port_appended(self):
        r = make_result(host="1.2.3.4", port="8080")
        self.assertEqual(fofatoto.build_url(r), "http://1.2.3.4:8080")

    def test_https_port_inference(self):
        for port in ("443", "8443", "4443"):
            r = make_result(host="a.com", port=port)
            expected = "https://a.com" if port == "443" else f"https://a.com:{port}"
            self.assertEqual(fofatoto.build_url(r), expected)

    def test_host_already_has_port(self):
        r = make_result(host="example.com:8080", port="8080", protocol="http")
        self.assertEqual(fofatoto.build_url(r), "http://example.com:8080")

    def test_dirty_protocol_takes_first(self):
        r = make_result(host="a.com", port="80", protocol="http,https")
        self.assertEqual(fofatoto.build_url(r), "http://a.com")


class DedupTest(unittest.TestCase):
    def test_dedup_by_user_fields(self):
        rows = [
            make_result(host="a", ip="1"),
            make_result(host="a", ip="2"),
            make_result(host="b", ip="1"),
        ]
        out = fofatoto.dedup_results(rows, fields="host")
        self.assertEqual([r.host for r in out], ["a", "b"])

    def test_dedup_by_explicit_field(self):
        rows = [
            make_result(host="a", ip="1"),
            make_result(host="b", ip="1"),
            make_result(host="c", ip="2"),
        ]
        out = fofatoto.dedup_results(rows, fields="host,ip", dedup_field="ip")
        self.assertEqual([(r.host, r.ip) for r in out], [("a", "1"), ("c", "2")])

    def test_dedup_by_url(self):
        rows = [
            make_result(host="http://a.com"),
            make_result(host="a.com", port="80"),
            make_result(host="b.com", port="80"),
        ]
        out = fofatoto.dedup_results(rows, fields="url", dedup_field="url")
        self.assertEqual([r.host for r in out], ["http://a.com", "b.com"])

    def test_dedup_by_extra_field(self):
        same_a = make_result(host="a")
        same_b = make_result(host="b")
        other = make_result(host="c")
        same_a._extra["fid"] = "one"
        same_b._extra["fid"] = "one"
        other._extra["fid"] = "two"
        out = fofatoto.dedup_results(
            [same_a, same_b, other], fields="host", dedup_field="fid"
        )
        self.assertEqual([r.host for r in out], ["a", "c"])

    def test_dedup_extra_does_not_collapse_known_field(self):
        a = make_result(host="a", ip="1")
        b = make_result(host="b", ip="2")
        a._extra["fid"] = "same"
        b._extra["fid"] = "same"
        out = fofatoto.dedup_results([a, b], fields="ip", dedup_field="ip")
        self.assertEqual(len(out), 2)

    def test_no_dedup_fields_returns_all(self):
        rows = [make_result(host="a"), make_result(host="a")]
        out = fofatoto.dedup_results(rows, fields="")
        self.assertEqual(len(out), 2)


class MergeDedupFieldsTest(unittest.TestCase):
    def test_appends_missing(self):
        self.assertEqual(fofatoto._merge_dedup_fields("ip,port", "ip,host"), "ip,port,host")

    def test_noop_when_covered(self):
        self.assertEqual(fofatoto._merge_dedup_fields("ip,host", "ip"), "ip,host")

    def test_no_dedup(self):
        self.assertEqual(fofatoto._merge_dedup_fields("ip", None), "ip")

    def test_appends_missing_in_dedup_order(self):
        # 两个及以上不在 -f 中的字段必须按 --dedup 顺序追加。
        # set 差集只有一种遍历顺序，正反两种调用里至少一种会在用 set 时失败。
        self.assertEqual(
            fofatoto._merge_dedup_fields("ip,port", "ip,host,domain"),
            "ip,port,host,domain",
        )
        self.assertEqual(
            fofatoto._merge_dedup_fields("ip,port", "domain,host"),
            "ip,port,domain,host",
        )


class ParseLimitTest(unittest.TestCase):
    def test_plain_number(self):
        self.assertEqual(fofatoto.parse_limit_value("100"), (False, 100))

    def test_max(self):
        self.assertEqual(fofatoto.parse_limit_value("max"), (True, 0))
        self.assertEqual(fofatoto.parse_limit_value("MAX"), (True, 0))

    def test_invalid(self):
        for bad in ("abc", "0", "-5", "1.5"):
            with self.assertRaises(ValueError):
                fofatoto.parse_limit_value(bad)


class PlaceholderTest(unittest.TestCase):
    def test_expand_placeholder_query(self):
        out = fofatoto.expand_placeholder_query("host={}", ["a.com", "b.com"], "{}")
        self.assertEqual(out, ["host=a.com", "host=b.com"])

    def test_normalize_batch_targets(self):
        self.assertEqual(
            fofatoto.normalize_batch_targets(
                ["  a.com  ", "# comment", "", "   ", "b.com", 3, None]
            ),
            ["a.com", "b.com"],
        )
        self.assertEqual(
            fofatoto.normalize_batch_targets("  a.com  \n# comment\n\nb.com\n"),
            ["a.com", "b.com"],
        )
        self.assertEqual(fofatoto.normalize_batch_targets(None), [])
        self.assertEqual(fofatoto.normalize_batch_targets({"a": 1}), [])

    def test_load_batch_targets(self):
        with tempfile.NamedTemporaryFile(
            "w", suffix=".txt", delete=False, encoding="utf-8"
        ) as f:
            f.write("# comment\n\na.com\n  b.com  \n")
            path = Path(f.name)
        try:
            targets = fofatoto.load_batch_targets(path)
            self.assertEqual(targets, ["a.com", "b.com"])
        finally:
            path.unlink(missing_ok=True)

    def test_load_batch_targets_missing_file(self):
        with self.assertRaises(FileNotFoundError):
            fofatoto.load_batch_targets(Path("Z:/nonexistent/xx.txt"))


class RetryHelpersTest(unittest.TestCase):
    def test_retryable_errors(self):
        for msg in ("[-501] 服务器内部错误", "timeout", "please try again later"):
            self.assertTrue(fofatoto._is_retryable_api_error(msg))

    def test_non_retryable(self):
        self.assertFalse(fofatoto._is_retryable_api_error("[-700] 无效key"))

    def test_retry_sleep_capped(self):
        err = fofatoto.FofaAPIError("[-501] 服务错误")
        self.assertEqual(fofatoto._retry_sleep_seconds(err, 99), 30)
        self.assertEqual(fofatoto._retry_sleep_seconds("other", 99), 8)


class SleepInterruptibleTest(unittest.TestCase):
    def test_immediate_cancel_raises(self):
        with mock.patch.object(fofatoto.time, "sleep") as sleep:
            with self.assertRaises(KeyboardInterrupt):
                fofatoto._sleep_interruptible(10, lambda: True)
        sleep.assert_not_called()

    def test_cancel_during_sleep(self):
        clock = {"now": 0.0}
        flag = {"v": False}

        def fake_sleep(seconds):
            flag["v"] = True
            clock["now"] += seconds

        with (
            mock.patch.object(fofatoto.time, "monotonic", side_effect=lambda: clock["now"]),
            mock.patch.object(fofatoto.time, "sleep", side_effect=fake_sleep) as sleep,
        ):
            with self.assertRaises(KeyboardInterrupt):
                fofatoto._sleep_interruptible(30, lambda: flag["v"])
        sleep.assert_called_once_with(0.25)

    def test_plain_sleep_completes(self):
        clock = {"now": 0.0}

        def fake_sleep(seconds):
            clock["now"] += seconds

        with (
            mock.patch.object(fofatoto.time, "monotonic", side_effect=lambda: clock["now"]),
            mock.patch.object(fofatoto.time, "sleep", side_effect=fake_sleep) as sleep,
        ):
            fofatoto._sleep_interruptible(0.05, lambda: False)
        sleep.assert_called_once_with(0.05)


class RedactTest(unittest.TestCase):
    def test_secret_replaced(self):
        self.assertEqual(
            fofatoto._redact_sensitive("boom key=ABC123", "ABC123"), "boom key=***"
        )

    def test_key_pattern_redacted(self):
        self.assertEqual(
            fofatoto._redact_sensitive("http://x?key=SECRET&size=1", "other"),
            "http://x?key=***&size=1",
        )

    def test_partial_and_nested_url_encoding_redact_only_the_matching_secret(self):
        key = "Token ñ/+"
        mixed = "%54oken+%c3%B1%2f%2B"
        nested = urllib.parse.quote(urllib.parse.quote_plus(key), safe="")
        unrelated = "token+%C3%b1%2F%2B"
        self.assertEqual(
            fofatoto._redact_sensitive(f"{unrelated} [{mixed}] [{nested}]", key),
            f"{unrelated} [***] [***]",
        )


class FofaResultTest(unittest.TestCase):
    def test_to_dict_drops_empty_known_fields(self):
        r = make_result(host="a.com")
        self.assertEqual(r.to_dict(), {"host": "a.com"})

    def test_to_dict_keeps_extra_even_if_empty(self):
        r = make_result(host="a.com")
        r._extra["custom"] = ""
        self.assertEqual(r.to_dict(), {"host": "a.com", "custom": ""})


class QueryModelTest(unittest.TestCase):
    def test_error_category_does_not_depend_on_wording_and_secrets_are_removed(self):
        secret, key = "web-private", "k+/=123"
        message = f"权限不足 {secret} {urllib.parse.quote(key, safe='')}"
        for exc, kind in (
            (fofatoto.FofaQueryBlocked(message), fofatoto.ErrorKind.BLOCKED),
            (fofatoto.FofaAPIError(message), fofatoto.ErrorKind.PROVIDER),
            (fofatoto.InvalidResponseError(message), fofatoto.ErrorKind.INVALID_RESPONSE),
            (fofatoto.QueryConversionError(message), fofatoto.ErrorKind.CONVERSION),
            (ValueError(message), fofatoto.ErrorKind.INVALID_INPUT),
            (RuntimeError(message), fofatoto.ErrorKind.INTERNAL),
        ):
            with self.subTest(kind=kind):
                issue = fofatoto.QueryError.capture(exc, key, secret)
                self.assertIs(issue.kind, kind)
                self.assertEqual(issue.message, "权限不足 *** ***")
                self.assertEqual(issue.stops_batch, kind is fofatoto.ErrorKind.BLOCKED)
                self.assertNotIn(secret, repr(issue))
                self.assertEqual(fofatoto.QueryError.capture(issue), issue)

    def test_preview_has_exactly_one_of_statistics_and_failure(self):
        failure = fofatoto.QueryError(fofatoto.ErrorKind.ACCOUNT, "账号不可用")
        with self.assertRaises(ValueError):
            fofatoto.PreviewResult("id", "")
        with self.assertRaises(ValueError):
            fofatoto.PreviewResult("id", "", stats=fofatoto.SearchStats(), error=failure)
        result = fofatoto.PreviewResult("id", "", error=failure)
        self.assertEqual(result.source_payload(), {
            "account_id": "id", "cache_scope": "", "query": "", "total": None,
            "returned": 0, "error": "账号不可用",
        })
        with self.assertRaises(ValueError):
            result.single_payload("fofa", "demo")

    def test_fofa_preview_converts_native_rows_without_mutating_export_data(self):
        client = fofatoto.FofaClient("https://example.invalid", "key-1", account_id="id")
        row = make_result(host="example.test", protocol="https", port="443", _extra={"extra_field": 0})
        original = fofatoto.SearchStats(total=10, results=[row])
        with mock.patch.object(client, "search", return_value=original):
            result = fofatoto._preview_search(client, "mock", "url,extra_field", 1)
        data = result.single_payload("fofa", "demo")
        self.assertEqual(data["results"][0]["url"], "https://example.test")
        self.assertEqual(data["results"][0]["extra_field"], 0)
        self.assertIs(original.results[0], row)
        self.assertNotIn("url", row.to_dict())
        self.assertNotIn("partial", data)
        self.assertNotIn("consume_quota", data)
        self.assertEqual(result.source_payload()["total"], 10)

    def test_hunter_preview_preserves_zero_quota_native_arrays_and_partial_error(self):
        client = fofatoto.HunterClient("https://example.invalid", "key-2", account_id="id")
        components = [{"name": "example", "version": "1"}]
        stats = fofatoto.SearchStats(
            total=10, results=[{"component": components}], partial=True,
            partial_error="失败 key-2 web-private", consume_quota=0,
            consume_quota_text="消耗 0", rest_quota_text="剩余 10",
        )
        with mock.patch.object(client, "search", return_value=stats):
            result = fofatoto._preview_search(
                client, "mock", "component", 10, aggregate=True, web_secret="web-private",
            )
        single, source = result.single_payload("hunter", "demo"), result.source_payload()
        self.assertIs(single["results"][0]["component"], components)
        self.assertIsNone(single["unique_ips"])
        self.assertTrue(single["partial"])
        self.assertEqual(single["partial_error"], "失败 *** ***")
        self.assertEqual(source["error"], single["partial_error"])
        self.assertEqual(source["returned"], 1)
        self.assertEqual(stats.partial_error, "失败 key-2 web-private")
        for name in ("total", "consume_quota", "consume_quota_text", "rest_quota_text"):
            self.assertEqual(single[name], getattr(stats, name))
            self.assertEqual(single[name], source[name])

    def test_aggregate_distinguishes_failure_empty_success_and_partial_without_error(self):
        error = fofatoto.QueryError(fofatoto.ErrorKind.PROVIDER, "失败")
        failed = fofatoto.PreviewResult("a", "scope", error=error)
        empty = fofatoto.PreviewResult("b", "scope", stats=fofatoto.SearchStats())
        partial = fofatoto.PreviewResult("b", "scope", stats=fofatoto.SearchStats(partial=True))
        for left, right, expected in (
            (failed, failed, False), (failed, empty, True),
            (empty, empty, False), (empty, partial, True),
        ):
            with self.subTest(left=left, right=right):
                data = fofatoto._aggregate_preview_payload({"fofa": left, "hunter": right}, ["source"])
                self.assertEqual(data["results"], [])
                self.assertIs(data["partial"], expected)
                if left is failed:
                    self.assertIsNone(data["sources"]["fofa"]["total"])
                if right is empty:
                    self.assertEqual(data["sources"]["hunter"]["total"], 0)

    def test_invalid_response_kind_survives_partial_results(self):
        fofa = fofatoto.FofaClient("https://example.invalid", "demo-fofa")
        with mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse({})):
            failed = fofatoto._preview_search(fofa, "mock", "title", 1)
        self.assertIs(failed.error.kind, fofatoto.ErrorKind.INVALID_RESPONSE)
        self.assertIsNone(failed.stats)

        hunter = fofatoto.HunterClient("https://example.invalid", "demo-hunter")
        invalid = {"total": 200, "arr": {}}
        with mock.patch.object(hunter, "_get", return_value=invalid):
            failed = fofatoto._preview_search(hunter, "mock", "ip", 1)
        self.assertIs(failed.error.kind, fofatoto.ErrorKind.INVALID_RESPONSE)
        first = {"total": 200, "arr": [{"ip": "192.0.2.1"}] * 100, "consume_quota": 5}
        with mock.patch.object(hunter, "_get", side_effect=[first, invalid]):
            stats = hunter.search("mock", size=200, fields=["ip"], page_interval=0)
        self.assertTrue(stats.partial)
        self.assertEqual(stats.issue("hunter"), failed.error)
        self.assertEqual((len(stats.results), stats.consume_quota), (100, 5))

    def test_batch_keeps_zero_success_distinct_from_all_failures(self):
        batch = fofatoto.BatchResult()
        batch.record(fofatoto.QueryError.capture(fofatoto.FofaAPIError("失败")))
        self.assertTrue(batch.all_failed)
        self.assertFalse(batch.partial)
        batch.record(fofatoto.SearchStats(total_quota_used=1))
        self.assertFalse(batch.all_failed)
        self.assertTrue(batch.partial)
        self.assertEqual((batch.completed_count, batch.failed_count, batch.total_quota_used), (1, 1, 1))
        self.assertEqual(batch.results, [])
        self.assertIsNone(batch.blocked)

    def test_partial_message_alone_does_not_override_explicit_error_kind(self):
        for kind in (fofatoto.ErrorKind.PROVIDER, fofatoto.ErrorKind.BLOCKED):
            with self.subTest(kind=kind):
                stats = fofatoto.SearchStats(results=[make_result()], total_quota_used=3)
                stats.mark_partial(fofatoto.QueryError(kind, "同一提示"))
                batch = fofatoto.BatchResult()
                batch.record(stats)
                self.assertTrue(batch.partial)
                self.assertEqual(batch.failed_count, 0)
                self.assertEqual(batch.total_quota_used, 3)
                self.assertEqual(batch.results, stats.results)
                self.assertIs(bool(batch.blocked), kind is fofatoto.ErrorKind.BLOCKED)


class SearchUrlAndParseTest(unittest.TestCase):
    """search() 的 URL 编码与结果解析（模拟 urlopen，不发真实请求）"""

    def _search(self, fields, payload, **kwargs):
        captured = {}

        def fake_urlopen(url, timeout=None):
            captured["url"] = _outbound_url(url)
            return FakeResponse(payload)

        client = fofatoto.FofaClient("https://fofa.info", "abc+key=123")
        with mock.patch.object(urllib.request, "urlopen", fake_urlopen):
            stats = client.search('title="t+"', size=10, fields=fields, **kwargs)
        return captured["url"], stats

    def test_url_params_encoded(self):
        import base64
        from urllib.parse import parse_qs, urlparse

        url, _ = self._search(
            "ip,port,url",
            {"error": False, "size": 1, "results": [["1.1.1.1", "80", "a.com", "http"]]},
        )
        q = parse_qs(urlparse(url).query)
        self.assertEqual(q["key"][0], "abc+key=123")
        self.assertEqual(base64.b64decode(q["qbase64"][0]).decode(), 'title="t+"')
        raw_plus = url.split("qbase64=", 1)[1].split("&", 1)[0]
        self.assertNotIn("+", raw_plus)
        self.assertEqual(q["fields"][0], "ip,port,host,protocol")

    def test_result_parsing_and_domain_inference(self):
        _, stats = self._search(
            "host,domain,unknown_field",
            {"error": False, "size": 2, "results": [["a.com", "", "X"]]},
        )
        r = stats.results[0]
        self.assertEqual(r.host, "a.com")
        self.assertEqual(r.domain, "a.com")
        self.assertEqual(r._extra["unknown_field"], "X")
        self.assertEqual(stats.total, 2)

    def test_short_row_pads_empty(self):
        _, stats = self._search(
            "ip,port", {"error": False, "size": 1, "results": [["1.1.1.1"]]}
        )
        self.assertEqual(stats.results[0].port, "")

    def test_invalid_fofa_response_never_counts_as_success(self):
        for payload in (
            None, [], {}, {"size": 2}, {"results": []},
            {"size": None, "results": []}, {"size": False, "results": []},
            {"size": -1, "results": []}, {"size": 1.5, "results": []},
            {"size": "private-detail", "results": []},
            {"size": 0, "results": None}, {"size": 1, "results": "private-detail"},
            {"size": 2, "results": [["ok"], {"host": "private-detail"}]},
        ):
            with (
                self.subTest(payload=payload),
                mock.patch.object(fofatoto._account_cache, "note_usage") as note,
                mock.patch.object(fofatoto, "_sleep_interruptible") as sleep,
            ):
                with self.assertRaisesRegex(fofatoto.FofaAPIError, "FOFA.*响应") as raised:
                    self._search("host", payload)
                self.assertNotIn("private-detail", str(raised.exception))
                note.assert_not_called()
                sleep.assert_not_called()

    def test_fofa_explicit_empty_page_and_string_rows_remain_valid(self):
        for total in (0, 5):
            with self.subTest(total=total), mock.patch.object(fofatoto._account_cache, "note_usage") as note:
                _, stats = self._search("host", {"size": total, "results": []})
                self.assertEqual((stats.total, stats.results), (total, []))
                note.assert_called_once_with(0, mock.ANY)
        _, stats = self._search("host", {"size": "1", "results": ["example.test"]})
        self.assertEqual(stats.total, 1)
        self.assertEqual(stats.results[0].host, "example.test")

    def test_single_search_reports_returned_row_quota(self):
        _, stats = self._search(
            "host", {"error": False, "size": 100, "results": [["a.example"], ["b.example"]]}
        )
        self.assertEqual(stats.total_quota_used, 2)


class QueryConversionTest(unittest.TestCase):
    def test_nested_conditions_preserve_escaped_content_and_grouping(self):
        literal = r'"研发 && (Preview) || \"Demo\" \\ system"'
        query = f'(title == {literal} || title != "")\n&& ( domain=example.test && port=443 )'
        hunter = f'(web.title=={literal} || web.title!="") && (domain.suffix="example.test" && ip.port="443")'
        fofa = f'(title=={literal} || title!="") && (domain="example.test" && port="443")'
        self.assertEqual(fofatoto.convert_query_syntax(query, "fofa", "hunter"), hunter)
        self.assertEqual(fofatoto.convert_query_syntax(hunter, "hunter", "fofa"), fofa)

    def test_field_and_value_mappings(self):
        cases = (
            ("hunter", 'domain_suffix=="example.test"', 'domain=="example.test"'),
            ("hunter", 'domain="baidu.com"', 'host="baidu.com"'),
            ("hunter", 'domain!="test.example.com"', 'host!="test.example.com"'),
            ("fofa", 'host=".Example.test"', 'domain=".Example.test"'),
            ("fofa", 'host!="test.example.com"', 'domain!="test.example.com"'),
            ("fofa", 'is_domain=true', 'is_domain="true"'),
            ("hunter", 'is_domain="false"', 'is_domain=false'),
            ("hunter", 'title="预览入口"', 'title="预览入口"'),
            ("hunter", 'server=="Example/1.0"', 'server=="Example/1.0"'),
            ("fofa", 'base_protocol="udp"', 'protocol.transport="udp"'),
            ("fofa", 'banner="Ready"', 'protocol.banner="Ready"'),
            ("fofa", 'header="X-Example"', 'header="X-Example"'),
            ("fofa", 'cname="edge.example.cdn"', 'cname_target="edge.example.cdn"'),
            ("hunter", 'cname_target=="edge.example.cdn"', 'cname=="edge.example.cdn"'),
            ("fofa", 'jarm="2ad2ad"', 'tls-jarm.hash="2ad2ad"'),
            ("hunter", 'tls-jarm.hash="2ad2ad"', 'jarm="2ad2ad"'),
            ("fofa", 'cert.sn="123456"', 'cert.serial_number="123456"'),
            ("hunter", 'cert.serial_number="123456"', 'cert.sn="123456"'),
            ("fofa", 'cert.domain="example.test"', 'cert.subject.suffix="example.test"'),
            ("hunter", 'cert.subject.suffix="example.test"', 'cert.domain="example.test"'),
            ("hunter", 'cert.issuer="Demo CA"', 'cert.issuer="Demo CA"'),
            ("fofa", 'ip="192.0.2.9/24"', 'ip="192.0.2.0/24"'),
            ("hunter", 'ip=="2001:0db8::1"', 'ip="2001:db8::1"'),
            ("hunter", 'ip.port!==0443', 'port!="443"'),
            ("hunter", 'status_code==200', 'status_code="200"'),
            ("fofa", 'asn=64500', 'as.number="64500"'),
            ("fofa", 'org="Example Corp"', 'as.org="Example Corp"'),
            ("hunter", 'as_org="Example Corp"', 'org="Example Corp"'),
            ("fofa", 'icp="京ICP备030173号"', 'icp.number="京ICP备030173号"'),
            ("hunter", 'icp="京ICP备030173号"', 'icp="京ICP备030173号"'),
            ("hunter", 'icp_number="京ICP备030173号"', 'icp="京ICP备030173号"'),
            ("hunter", 'icp.number="京ICP备030173号"', 'icp="京ICP备030173号"'),
            ("fofa", 'cert="example.test"', 'cert="example.test"'),
            ("hunter", 'cert="example.test"', 'cert="example.test"'),
            ("fofa", 'cert.subject.org="Example Inc"', 'cert.subject_org="Example Inc"'),
            ("hunter", 'cert.subject_org="Example Inc"', 'cert.subject.org="Example Inc"'),
            ("fofa", 'cert.issuer.org="DigiCert"', 'cert.issuer_org="DigiCert"'),
            ("hunter", 'cert.issuer_org="DigiCert"', 'cert.issuer.org="DigiCert"'),
            ("fofa", 'cert.is_expired=true', 'cert.is_expired="true"'),
            ("hunter", 'cert.is_expired="false"', 'cert.is_expired=false'),
            ("fofa", 'os="Linux"', 'ip.os="Linux"'),
            ("hunter", 'ip.os="Windows"', 'os="Windows"'),
            ("hunter", 'os="Ubuntu"', 'os="Ubuntu"'),
            ("hunter", 'ip.country="中国"', 'country="CN"'),
            ("hunter", 'ip.country="美国"', 'country="US"'),
            ("hunter", 'ip.country="日本"', 'country="JP"'),
            ("hunter", 'ip.country="中国香港"', 'country="HK"'),
            ("hunter", 'ip.country="香港"', 'country="HK"'),
            ("fofa", 'country="cn"', 'ip.country="CN"'),
            ("fofa", 'region="Guangdong"', 'ip.province="广东"'),
            ("hunter", 'ip.province="广东省"', 'region="Guangdong"'),
            ("hunter", 'ip.province="内蒙古自治区"', 'region="Inner Mongolia"'),
            ("hunter", 'ip.province="中国香港"', 'region="Hong Kong"'),
            ("fofa", 'region="California"', 'ip.province="California"'),
            ("hunter", 'ip.province="California"', 'region="California"'),
            ("fofa", 'city="Dongguan"', 'ip.city="东莞"'),
            ("fofa", 'city="Xi\'an"', 'ip.city="西安"'),
            ("hunter", 'ip.city="南京市"', 'city="Nanjing"'),
            ("hunter", 'ip.city="石家庄市"', 'city="Shijiazhuang"'),
            ("hunter", 'ip.city="中国香港"', 'city="Hong Kong"'),
            ("fofa", 'city="San Jose"', 'ip.city="圣何塞"'),
            ("hunter", 'ip.city="圣何塞"', 'city="San Jose"'),
            ("fofa", 'city="Ho Chi Minh City"', 'ip.city="胡志明市"'),
            ("hunter", 'ip.city="胡志明市"', 'city="Ho Chi Minh City"'),
            ("hunter", 'ip.city="Ho Chi Minh City"', 'city="Ho Chi Minh City"'),
            ("fofa", 'is_ipv6=true', 'is_ipv6="true"'),
            ("hunter", 'is_ipv6="false"', 'is_ipv6=false'),
        )
        for source, query, expected in cases:
            with self.subTest(source=source, query=query):
                target = "hunter" if source == "fofa" else "fofa"
                self.assertEqual(fofatoto.convert_query_syntax(query, source, target), expected)

    def test_non_equivalent_or_unsupported_conditions_are_rejected(self):
        cases = (
            ("fofa", 'host=="example.test"', "域名包含查询"),
            ("hunter", 'domain=="example.test"', "域名包含查询"),
            ("hunter", 'domain!=="example.test"', "域名包含查询"),
            ("hunter", 'domain!="http"', "带点的域名片段"),
            ("hunter", 'domain="http"', "带点的域名片段"),
            ("hunter", 'domain="192.0.2.1"', "带点的域名片段"),
            ("hunter", 'domain!=""', 'is_domain="true"'),
            ("fofa", 'host="https://example.test:443"', "带点的域名片段"),
            ("fofa", 'type="service"', "is_web"),
            ("hunter", 'cert.is_trust=true', "cert.is_valid"),
            ("hunter", 'ip.port_count>"2"', r"运算符 >"),
            ("fofa", 'cname_domain="siteforce.com"', "cname_target"),
            ("hunter", 'web.body="Example"', "渲染"),
            ("fofa", 'title*="Preview?"', r"运算符 \*="),
            ("hunter", 'web.title!=="Preview"', "精确排除"),
            ("fofa", 'title==""', "空值条件"),
            ("fofa", 'ip="2001:db8::/32"', "IPv6 网段"),
            ("hunter", 'ip=="192.0.2.0/24"', "精确比较"),
            ("fofa", 'ip="192.0.2.1/65536"', "CIDR"),
            ("hunter", 'ip.port="65536"', "取值范围"),
            ("hunter", 'ip.country="火星"', "两位国家代码"),
            ("hunter", 'ip.province="火星省"', "英文名映射"),
            ("hunter", 'ip.city="未收录城"', "英文名映射"),
            ("fofa", 'app="Nginx"', "指纹命名体系"),
            ("hunter", 'icp.name="示例公司"', "备案企业名称"),
            ("fofa", 'after="2026-01-01"', "时间窗口"),
            ("hunter", 'cert.sha-256="abcdef"', "cert.sha-256"),
            ("fofa", 'is_ipv6!=true', "布尔字段"),
            ("fofa", r'header="X-Test\q"', "转义"),
            ("fofa", 'icon_hash="1234"', "图标指纹"),
        )
        for source, query, message in cases:
            with self.subTest(source=source, query=query):
                target = "hunter" if source == "fofa" else "fofa"
                with self.assertRaisesRegex(fofatoto.QueryConversionError, message):
                    fofatoto.convert_query_syntax(query, source, target)

    def test_icon_pair_conversion_and_validation(self):
        md5 = "0123456789abcdef0123456789abcdef"
        pairs = {"-123456789": md5}
        self.assertEqual(
            fofatoto.convert_query_syntax('icon_hash="-123456789" && country="CN"', "fofa", "hunter", icon_pairs=pairs),
            f'web.icon="{md5}" && ip.country="CN"',
        )
        self.assertEqual(
            fofatoto.convert_query_syntax(f'web.icon="{md5.upper()}" && ip.province="广东省"', "hunter", "fofa", icon_pairs=pairs),
            'icon_hash="-123456789" && region="Guangdong"',
        )
        self.assertEqual(
            fofatoto.convert_query_syntax('icon_hash!="-123456789"', "fofa", "hunter", icon_pairs=pairs),
            f'web.icon!="{md5}"',
        )
        with self.assertRaisesRegex(fofatoto.QueryConversionError, "图标指纹.*MurmurHash3.*MD5.*Icon 提取"):
            fofatoto.convert_query_syntax('icon_hash="999"', "fofa", "hunter", icon_pairs=pairs)
        with self.assertRaisesRegex(fofatoto.QueryConversionError, "图标指纹映射格式无效"):
            fofatoto.convert_query_syntax('title="A"', "fofa", "hunter", icon_pairs=["bad"])
        # 超长数字和 Unicode 非 ASCII 数字不得通过 _ICON_HASH_RE 校验
        with self.assertRaisesRegex(fofatoto.QueryConversionError, "图标指纹"):
            fofatoto.convert_query_syntax(
                'icon_hash="1234567890123"', "fofa", "hunter", icon_pairs={"1234567890123": md5},
            )
        with self.assertRaisesRegex(fofatoto.QueryConversionError, "图标指纹"):
            fofatoto.convert_query_syntax(
                'icon_hash="١٢٣"', "fofa", "hunter", icon_pairs={"١٢٣": md5},
            )

    def test_editor_draft_allows_empty_equals_placeholders_only_when_opted_in(self):
        self.assertEqual(
            fofatoto.convert_query_syntax(
                'web.title="" && ip.port="" && domain="" && icp.number="" && ip.country=""',
                "hunter", "fofa", allow_empty_placeholders=True,
            ),
            'title="" && port="" && host="" && icp="" && country=""',
        )
        self.assertEqual(
            fofatoto.convert_query_syntax(
                'title="" && port="443" && region=""',
                "fofa", "hunter", allow_empty_placeholders=True,
            ),
            'web.title="" && ip.port="443" && ip.province=""',
        )
        # 严格搜索模式仍拒绝空值条件，且 == "" / icon_hash="" / bool="" 即使在草稿模式也拒绝
        for query, allow in (
            ('web.title=""', False),
            ('web.title==""', True),
            ('icon_hash=""', True),
            ('is_ipv6=""', True),
            ('is_domain=""', True),
        ):
            with self.subTest(query=query, allow=allow):
                source = "hunter" if query.startswith("web.") else "fofa"
                target = "fofa" if source == "hunter" else "hunter"
                with self.assertRaisesRegex(fofatoto.QueryConversionError, "空值条件"):
                    fofatoto.convert_query_syntax(query, source, target, allow_empty_placeholders=allow)

    def test_malformed_queries_and_ambiguous_logic_report_positions(self):
        cases = (
            ('title="A" && title="B"\n|| title="C"', "第 2 行第 1 列.*括号"),
            ('title="A" &&\n  port = "70000"', "第 2 行第 10 列.*取值范围"),
            ('ip=\n  invalid', "第 2 行第 3 列.*CIDR"),
            ('(title="A"', "左括号未闭合"),
            ('title="A")', "右括号"),
            ('title="A', "双引号未闭合"),
            ('title="A" && ', "缺少字段条件"),
            ('title="A" | title="B"', "条件之间"),
            ('title=“A”', "英文双引号"),
            ('ip_filter(ip="192.0.2.1")', "函数"),
            ('keyword', "比较运算符"),
        )
        for query, message in cases:
            with self.subTest(query=query):
                with self.assertRaisesRegex(fofatoto.QueryConversionError, message):
                    fofatoto.convert_query_syntax(query, "fofa", "hunter")

    def test_native_query_passes_through_and_source_target_are_validated(self):
        native = ' (title*="Preview*" || ip="192.0.2.1") '
        self.assertEqual(fofatoto.convert_query_syntax(native, "fofa", "FOFA"), native)
        for query, source, target in (("", "fofa", "hunter"), ("q", "auto", "hunter"), ("q", [], "hunter")):
            with self.subTest(source=source):
                with self.assertRaises(fofatoto.QueryConversionError):
                    fofatoto.convert_query_syntax(query, source, target)


class SearchRetryTest(unittest.TestCase):
    def test_api_error_raised_after_non_retryable(self):
        def fake_urlopen(url, timeout=None):
            return FakeResponse({"error": True, "errmsg": "[-700] 无效key"})

        client = fofatoto.FofaClient("https://fofa.info", "test-search-key")
        with mock.patch.object(urllib.request, "urlopen", fake_urlopen):
            with self.assertRaises(fofatoto.FofaAPIError) as ctx:
                client.search("q", fields="ip")
        self.assertIn("无效key", str(ctx.exception))

    def test_error_message_redacts_key(self):
        def fake_urlopen(url, timeout=None):
            raise OSError("conn to host SECRETKEY refused")

        client = fofatoto.FofaClient("https://fofa.info", "SECRETKEY")
        with mock.patch.object(urllib.request, "urlopen", fake_urlopen):
            with self.assertRaises(fofatoto.FofaAPIError) as ctx:
                client.search("q", fields="ip", max_retries=1)
        self.assertNotIn("SECRETKEY", str(ctx.exception))

    def test_fofa_search_closes_http_error(self):
        body = io.BytesIO(b"rate limited")
        err = urllib.error.HTTPError("https://fofa.info/api", 429, "Too Many", {}, body)
        client = fofatoto.FofaClient("https://fofa.info", "test-key")
        with (
            mock.patch.object(
                urllib.request,
                "urlopen",
                side_effect=[err, FakeResponse({"error": False, "size": 0, "results": []})],
            ),
            mock.patch.object(fofatoto, "_sleep_interruptible"),
        ):
            stats = client.search("q", fields="ip")
        self.assertEqual(stats.total, 0)
        self.assertTrue(body.closed)

    def test_network_and_api_retry_details_redact_raw_and_encoded_key(self):
        key = "test-secret +/=123"
        quoted = urllib.parse.quote(key, safe="")
        query_encoded = urllib.parse.quote_plus(key)
        mixed = quoted.replace("%2B", "%2b").replace("%3D", "%3d")
        client = fofatoto.FofaClient("https://fofa.info", key)
        retry = mock.Mock()
        detail = f"temporary error with {key} / {quoted} / {query_encoded} / {mixed}"
        responses = [OSError(detail), FakeResponse({"error": True, "errmsg": detail})]
        with (
            mock.patch.object(urllib.request, "urlopen", side_effect=responses),
            mock.patch.object(fofatoto, "_sleep_interruptible"),
            self.assertRaises(fofatoto.FofaAPIError) as error,
        ):
            client.search("q", max_retries=2, retry_callback=retry)
        retry.assert_called_once()
        for reported in (str(error.exception), str(retry.call_args.args[2])):
            self.assertIn("temporary error", reported)
            for value in (key, quoted, query_encoded, mixed):
                self.assertNotIn(value, reported)

    def test_cli_account_and_search_errors_redact_upstream_keys(self):
        key = "cli-test-key+/=é"
        encoded = urllib.parse.quote(key, safe="")
        lowercase = re.sub(r"%[0-9A-F]{2}", lambda match: match[0].lower(), encoded)
        partial = encoded.replace("cli", "%63l%69", 1).replace("%2B", "%2b")
        nested = urllib.parse.quote(encoded, safe="")
        spellings = (key, encoded, lowercase, partial, nested)
        client = fofatoto.FofaClient("https://fofa.info", key)
        response = FakeResponse({"error": True, "errmsg": "invalid credential " + " / ".join(spellings)})
        args = fofatoto.build_parser().parse_args(["q", "-l", "1"])
        with (
            mock.patch.object(urllib.request, "urlopen", return_value=response),
            mock.patch.object(sys, "stdout", io.StringIO()) as stdout,
            mock.patch.object(sys, "stderr", io.StringIO()) as stderr,
        ):
            fofatoto.print_account_status(client)
            with self.assertRaises(SystemExit) as error:
                fofatoto.handle_single_mode(client, args)
            self.assertEqual(error.exception.code, 1)
            fofatoto.run_batch_search(client, ["q"], args)
        self.assertEqual(stderr.getvalue().count("invalid credential"), 2)
        self.assertIn("invalid credential", stdout.getvalue())
        for value in spellings:
            self.assertNotIn(value, stdout.getvalue() + stderr.getvalue())

    def test_fofa_search_does_not_retry_non_retryable_http_4xx_and_extracts_json_error(self):
        key = "relay-key-secret"
        body = io.BytesIO(
            json.dumps({"error": True, "errmsg": f"API Key格式错误 {key}"}).encode("utf-8")
        )
        err = urllib.error.HTTPError("https://fafaapi.info/api/v1/search/all", 400, "Bad Request", {}, body)
        with _isolated_account_cache():
            client = fofatoto.FofaClient("https://fafaapi.info", key)
            client._budget().requests_left = 5
            with (
                mock.patch.object(urllib.request, "urlopen", side_effect=[err]) as upstream,
                mock.patch.object(fofatoto, "_sleep_interruptible") as sleep,
                self.assertRaises(fofatoto.FofaAPIError) as ctx,
            ):
                client.search("q", fields="ip")
            self.assertEqual(upstream.call_count, 1)
            sleep.assert_not_called()
            self.assertTrue(body.closed)
            self.assertNotIsInstance(ctx.exception, fofatoto.FofaQueryBlocked)
            self.assertIn("API Key格式错误", str(ctx.exception))
            self.assertNotIn(key, str(ctx.exception))
            self.assertEqual(client._budget().requests_left, 4)

    def test_fofa_search_retries_http_429_with_extracted_json_detail_and_rate_limit_backoff(self):
        key = "retry-secret-key"
        body = io.BytesIO(
            json.dumps({"error": True, "errmsg": f"请求过于频繁 {key}"}).encode("utf-8")
        )
        err = urllib.error.HTTPError("https://fafaapi.info/api/v1/search/all", 429, "Too Many", {}, body)
        retry = mock.Mock()
        with _isolated_account_cache():
            client = fofatoto.FofaClient("https://fafaapi.info", key)
            with (
                mock.patch.object(
                    urllib.request,
                    "urlopen",
                    side_effect=[err, FakeResponse({"error": False, "size": 0, "results": []})],
                ),
                mock.patch.object(fofatoto, "_sleep_interruptible") as sleep,
            ):
                stats = client.search("q", fields="ip", retry_callback=retry)
        self.assertEqual(stats.total, 0)
        self.assertTrue(body.closed)
        retry.assert_called_once()
        retry_msg = str(retry.call_args.args[2])
        self.assertIn("请求过于频繁", retry_msg)
        self.assertNotIn(key, retry_msg)
        sleep.assert_called_once_with(10, None)


class ApiRequestHeadersTest(unittest.TestCase):
    """真实接口前置 WAF 会拒绝 Python-urllib 默认标识，所有 API 请求应自带客户端 UA。"""

    def test_api_requests_send_json_accept_and_client_user_agent(self):
        calls = []

        def fake_urlopen(request, timeout=None):
            if not isinstance(request, urllib.request.Request):
                self.fail("API 请求需要传入 urllib.request.Request")
            calls.append(request)
            if "/openApi/" in request.full_url:
                return FakeResponse({"code": 200, "data": {"total": 0, "arr": []}})
            if "/info/my" in request.full_url or "/validate-key" in request.full_url:
                return FakeResponse({"isvip": True, "valid": True})
            if len(calls) == 4:
                raise OSError("temporary network glitch")
            return FakeResponse({"error": False, "size": 0, "results": []})

        expected_ua = f"fofatoto/{fofatoto.APP_VERSION}"
        with (
            _isolated_account_cache(),
            mock.patch.object(urllib.request, "urlopen", fake_urlopen),
            mock.patch.object(fofatoto, "_sleep_interruptible"),
        ):
            fofatoto.FofaClient("https://fofa.info", "test-key").get_usage()
            fofatoto.FofaClient(
                "https://fafaapi.info",
                "test-key",
                "https://fafaapi.info/fofaapi/v1/validate-key?key=test-key",
            ).get_usage()
            fofatoto.HunterClient("https://hunter.qianxin.com", "test-key")._get(
                "userInfo", {}, "获取用量失败"
            )
            fofatoto.FofaClient("https://fofa.info", "test-key").search("host=example.test")
            fofatoto.HunterClient("https://hunter.qianxin.com", "test-key").search(
                'domain="example.test"', size=10, fields=["ip", "port"]
            )

        self.assertEqual(len(calls), 6)
        self.assertIsNot(calls[3], calls[4])
        expected_hosts = (
            "fofa.info",
            "fafaapi.info",
            "hunter.qianxin.com",
            "fofa.info",
            "fofa.info",
            "hunter.qianxin.com",
        )
        for request, host in zip(calls, expected_hosts):
            self.assertEqual(urllib.parse.urlparse(request.full_url).hostname, host)
            self.assertEqual(request.get_header("User-agent"), expected_ua)
            self.assertEqual(request.get_header("Accept"), "application/json")
            self.assertNotIn("Python-urllib", expected_ua)


class FofaBudgetTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(_isolated_account_cache())
        self.client = fofatoto.FofaClient("https://example.invalid", "budget-test-key")
        self.urlopen = self.enterContext(mock.patch.object(urllib.request, "urlopen"))
        self.sleep = self.enterContext(mock.patch.object(fofatoto, "_sleep_interruptible"))

    def _usage(self, **info):
        self.urlopen.return_value = FakeResponse(info)
        self.client.get_usage()
        self.urlopen.reset_mock()

    def test_known_limits_apply_before_network_and_respect_relay_units(self):
        self._usage(remain_api_query="1", remain_api_data="3", fofa_point=100)
        with self.assertRaisesRegex(fofatoto.FofaQueryBlocked, "数据量"):
            self.client.search("mock", size=4)
        self.urlopen.assert_not_called()
        self.urlopen.return_value = FakeResponse({"size": 0, "results": [], "consumed_fpoint": "0"})
        self.client.search("mock", size=3)
        with self.assertRaisesRegex(fofatoto.FofaQueryBlocked, "次数"):
            self.client.search("mock", size=1)
        self.urlopen.assert_called_once()
        self.client = fofatoto.FofaClient("https://relay.invalid", "test-relay", "https://relay.invalid/info")
        self._usage(totalRemaining=500, todayRemaining=0, valid=True)
        with self.assertRaisesRegex(fofatoto.FofaQueryBlocked, "次数"):
            self.client.search("mock", size=1)
        self.urlopen.assert_not_called()

    def test_unknown_limits_are_not_zero_and_known_rows_charge_actual_results(self):
        self._usage(remain_api_query=-1, remain_api_data=3, remain_free_point=0)
        self.urlopen.return_value = FakeResponse({"size": 1, "results": ["example.test"]})
        for size in (3, 2, 1):
            self.client.search("mock", fields="host", size=size)
        with self.assertRaisesRegex(fofatoto.FofaQueryBlocked, "数据量"):
            self.client.search("mock", size=1)
        self.assertEqual(self.urlopen.call_count, 3)

    def test_inflight_requests_share_reservation_and_stale_usage_cannot_replenish(self):
        self._usage(remain_api_query=1, remain_api_data=10)
        sibling = fofatoto.FofaClient(self.client.base_url, self.client.key)
        budget = sibling._budget()
        checkpoint = budget.checkpoint()

        def in_flight(*args, **kwargs):
            with self.assertRaises(fofatoto.FofaQueryBlocked):
                sibling.search("mock", size=1)
            return FakeResponse({"size": 0, "results": []})

        self.urlopen.side_effect = in_flight
        self.client.search("mock", size=1)
        budget.refresh({"remain_api_query": 10, "remain_api_data": 10}, checkpoint)
        with self.assertRaises(fofatoto.FofaQueryBlocked):
            sibling.search("mock", size=1)
        self.urlopen.assert_called_once()

    def test_first_usage_read_accounts_for_queries_finished_while_waiting(self):
        def respond(url, timeout=None):
            url = _outbound_url(url)
            if "/info/my" in url:
                self.client.search("mock", fields="host", size=1)
                return FakeResponse({"remain_api_query": 10, "remain_api_data": 1})
            return FakeResponse({"size": 1, "results": ["example.test"]})

        self.urlopen.side_effect = respond
        self.assertEqual(self.client.get_usage()["remain_api_data"], 1)
        with self.assertRaisesRegex(fofatoto.FofaQueryBlocked, "数据量"):
            self.client.search("mock", size=1)
        self.assertEqual(self.urlopen.call_count, 2)

    def test_positive_point_signal_keeps_rows_and_blocks_only_this_credential(self):
        for name in ("consumed_fpoint", "required_fpoints"):
            with self.subTest(name=name), _isolated_account_cache():
                self.urlopen.return_value = FakeResponse({"size": 1, "results": ["example.test"], name: "0.5"})
                stats = self.client.search("mock", fields="host", size=1)
                self.assertEqual([r.host for r in stats.results], ["example.test"])
                self.assertTrue(stats.partial)
                self.assertIn("F 点", stats.partial_error)
                self._usage(remain_api_query=100, remain_api_data=100)
                sibling = fofatoto.FofaClient(self.client.base_url, self.client.key)
                with self.assertRaises(fofatoto.FofaQueryBlocked):
                    sibling.search("mock", size=1)
                self.urlopen.assert_not_called()
                self.urlopen.return_value = FakeResponse({"size": 0, "results": []})
                other = fofatoto.FofaClient(self.client.base_url, "another-budget-test-key")
                self.assertFalse(other.search("mock").partial)
                self.urlopen.assert_called_once()

    def test_billing_signal_takes_priority_over_malformed_result(self):
        self.urlopen.return_value = FakeResponse({"results": [], "consumed_fpoint": 1})
        with self.assertRaisesRegex(fofatoto.FofaQueryBlocked, "F 点"):
            self.client.search("mock")
        self.urlopen.assert_called_once()
        self.sleep.assert_not_called()

    def test_billing_and_permission_errors_take_priority_over_retries(self):
        for message in ("额度已用尽，请稍候重试", "权限不足，服务错误", "F 点不足，try again"):
            with self.subTest(message=message), _isolated_account_cache():
                self.urlopen.reset_mock()
                self.urlopen.return_value = FakeResponse({"error": True, "errmsg": message + self.client.key})
                with self.assertRaises(fofatoto.FofaQueryBlocked) as raised:
                    self.client.search("mock")
                self.assertNotIn(self.client.key, str(raised.exception))
                self.urlopen.assert_called_once()
                self.sleep.assert_not_called()
        self.enterContext(_isolated_account_cache())
        body = io.BytesIO(b'{"required_fpoints": 1}')
        self.urlopen.side_effect = urllib.error.HTTPError("https://example.invalid", 429, "retry", {}, body)
        with self.assertRaises(fofatoto.FofaQueryBlocked):
            self.client.search("mock")
        self.assertTrue(body.closed)
        self.sleep.assert_not_called()

    def test_http_401_and_403_block_preserves_status_and_redacts_json_detail(self):
        with _isolated_account_cache():
            client = fofatoto.FofaClient("https://example.invalid", "auth-block-secret")
            body_403 = io.BytesIO(b"error code: 1010\n")
            self.urlopen.side_effect = urllib.error.HTTPError(
                "https://example.invalid/api/v1/search/all", 403, "Forbidden", {}, body_403
            )
            with self.assertRaises(fofatoto.FofaQueryBlocked) as raised_403:
                client.search("mock")
            self.assertIn("HTTP 403", str(raised_403.exception))
            self.assertTrue(body_403.closed)
            self.assertEqual(self.urlopen.call_count, 1)
            self.sleep.assert_not_called()

            self.urlopen.reset_mock()
            body_401 = io.BytesIO(
                json.dumps({"error": True, "errmsg": f"未授权或平台密钥无效 {client.key}"}).encode("utf-8")
            )
            self.urlopen.side_effect = urllib.error.HTTPError(
                "https://example.invalid/api/v1/search/all", 401, "Unauthorized", {}, body_401
            )
            with self.assertRaises(fofatoto.FofaQueryBlocked) as raised_401:
                client.search("mock")
            self.assertIn("HTTP 401", str(raised_401.exception))
            self.assertIn("未授权或平台密钥无效", str(raised_401.exception))
            self.assertNotIn(client.key, str(raised_401.exception))
            self.assertTrue(body_401.closed)
            self.assertEqual(self.urlopen.call_count, 1)
            self.sleep.assert_not_called()

            # HTTP 401/403 只停止当前任务，不永久锁死该凭据
            self.urlopen.side_effect = None
            self.urlopen.return_value = FakeResponse({"size": 0, "results": []})
            stats = client.search("mock")
            self.assertEqual(stats.total, 0)

    def test_retry_cannot_spend_an_exhausted_budget(self):
        self._usage(remain_api_query=1, remain_api_data=100)
        self.urlopen.side_effect = TimeoutError("timeout")
        with self.assertRaises(fofatoto.FofaQueryBlocked):
            self.client.search("mock", size=1)
        self.urlopen.assert_called_once()
        self.sleep.assert_not_called()

    def test_unlimited_export_still_checks_remaining_budget_after_probe(self):
        self._usage(remain_api_query=2, remain_api_data=9)
        self.urlopen.return_value = FakeResponse({"size": 10, "results": [["one.example"]]})
        with self.assertRaisesRegex(fofatoto.FofaQueryBlocked, "数据量"):
            self.client.search_all_efficient("mock", max_size=0, fields="host")
        self.urlopen.assert_called_once()
        self.assertEqual(self.client._budget().rows_left, 8)

    def test_deep_export_stops_on_probe_or_later_billing_signal(self):
        for charged_page in (1, 2):
            with self.subTest(charged_page=charged_page), _isolated_account_cache():
                self.urlopen.reset_mock()
                self.urlopen.side_effect = [
                    FakeResponse({"size": 4, "results": [["example.test", "2026-01-01 00:00:00"]] * n,
                                  "consumed_fpoint": int(i == charged_page)})
                    for i, n in enumerate((1, 4), 1)
                ]
                stats = self.client.search_all_efficient("mock", fields="host")
                self.assertEqual(self.urlopen.call_count, charged_page)
                self.assertTrue(stats.partial)
                self.assertIn("F 点", stats.partial_error)
                self.assertEqual([row.host for row in stats.results], ["example.test"])

    def test_cli_batch_does_not_advance_after_block(self):
        args = mock.Mock(limit="1", fields="host", dedup="", full=False)
        self.urlopen.return_value = FakeResponse({"error": True, "errmsg": "额度不足"})
        with mock.patch("builtins.print"), mock.patch.object(fofatoto.time, "sleep") as wait:
            rows = fofatoto.run_batch_search(self.client, ["first", "second"], args)
        self.assertEqual(rows, [])
        self.urlopen.assert_called_once()
        wait.assert_not_called()


class SearchAllEfficientCursorTest(unittest.TestCase):
    """坏的 lastupdatetime 必须停住；合法时间戳仍把 before 前移 1 秒。"""

    @staticmethod
    def _call(url: str) -> tuple[str, str]:
        from urllib.parse import parse_qs, urlparse

        url = _outbound_url(url)
        params = parse_qs(urlparse(url).query)
        query = base64.b64decode(params["qbase64"][0]).decode()
        return query, params["size"][0]

    def _run(self, stamp: str, query: str = 'host="example.com"'):
        # 4 行满页、去重后只剩 2 条：低于目标，短页条件也不成立。
        rows = [["a.example", stamp], ["b.example", stamp]] * 2
        calls = []
        served = False

        def fake_urlopen(url, timeout=None):
            nonlocal served
            calls.append(url)
            if self._call(url)[1] == "1":
                return FakeResponse(
                    {"error": False, "size": 4, "results": [rows[0]]}
                )
            if not served:
                served = True
                return FakeResponse({"error": False, "size": 4, "results": rows})
            # 旧实现会反复请求同一窗口；空页让回归时能停下来。
            return FakeResponse({"error": False, "size": 4, "results": []})

        client = fofatoto.FofaClient("https://fofa.info", "k")
        with mock.patch.object(urllib.request, "urlopen", fake_urlopen):
            stats = client.search_all_efficient(
                query,
                fields="host,lastupdatetime",
                api_rate_limit=0,
            )
        return [self._call(url) for url in calls], stats

    def test_bad_lastupdatetime_does_not_rerequest_same_window(self):
        calls, stats = self._run("not-a-time")
        self.assertEqual(
            calls,
            [
                ('host="example.com"', "1"),
                ('host="example.com"', "4"),
            ],
        )
        self.assertEqual(
            sorted(r.host for r in stats.results), ["a.example", "b.example"]
        )
        self.assertFalse(stats.partial)

    def test_valid_lastupdatetime_steps_cursor_back_one_second(self):
        calls, stats = self._run("2020-06-07 08:09:10")
        self.assertEqual(
            calls,
            [
                ('host="example.com"', "1"),
                ('host="example.com"', "4"),
                (
                    '(host="example.com") && before="2020-06-07 08:09:09"',
                    "2",
                ),
            ],
        )
        self.assertEqual(len(stats.results), 2)
        self.assertFalse(stats.partial)

    def test_cursor_applies_to_every_branch_of_or_query(self):
        query = 'domain="a.example" || domain="b.example"'
        calls, _ = self._run("2020-06-07 08:09:10", query=query)
        self.assertEqual(calls[0][0], query)
        self.assertEqual(calls[1][0], query)
        self.assertEqual(
            calls[2][0], f'({query}) && before="2020-06-07 08:09:09"'
        )

    def test_non_advancing_cursor_stops_with_partial_results(self):
        for second_stamp in ("2020-06-07 08:09:10", "2020-06-07 09:00:00"):
            with self.subTest(second_stamp=second_stamp):
                calls = []
                events = []

                def fake_urlopen(url, timeout=None):
                    calls.append(self._call(url))
                    size = int(calls[-1][1])
                    stamp = "2020-06-07 08:09:10" if len(calls) <= 2 else second_stamp
                    rows = [["a.example", stamp], ["b.example", stamp]] * 3
                    # 旧代码会继续重复查询；限制模拟响应数，避免测试自身死循环。
                    return FakeResponse({
                        "error": False, "size": 6,
                        "results": rows[:size] if len(calls) <= 4 else [],
                    })

                client = fofatoto.FofaClient("https://fofa.info", "k")
                with mock.patch.object(urllib.request, "urlopen", fake_urlopen):
                    stats = client.search_all_efficient(
                        'host="example.com"', fields="host,lastupdatetime",
                        api_rate_limit=0,
                        progress_callback=events.append,
                    )
                self.assertEqual(len(calls), 3)
                self.assertEqual([r.host for r in stats.results], ["a.example", "b.example"])
                self.assertTrue(stats.partial)
                self.assertEqual(stats.total_quota_used, 11)
                self.assertIn(
                    fofatoto.EVENT_ERROR_PARTIAL, [event["event"] for event in events]
                )


class SearchAllEfficientSmallTargetTest(unittest.TestCase):
    """深度导出只根据预估总量与正数上限计算目标。"""

    @staticmethod
    def _size(url: str) -> str:
        from urllib.parse import parse_qs, urlparse

        url = _outbound_url(url)
        return parse_qs(urlparse(url).query)["size"][0]

    def _run(self, total: int, rows: list, max_size: int = 0):
        calls = []
        events = []

        def fake_urlopen(url, timeout=None):
            calls.append(self._size(url))
            page = rows if len(calls) > 1 else (rows[:1] if rows else [])
            return FakeResponse({"error": False, "size": total, "results": page})

        client = fofatoto.FofaClient("https://fofa.info", "k")
        with mock.patch.object(urllib.request, "urlopen", fake_urlopen):
            stats = client.search_all_efficient(
                'host="example.com"',
                max_size=max_size,
                fields="host",
                api_rate_limit=0,
                progress_callback=events.append,
            )
        return calls, events, stats

    def test_one_hit_fetches_the_row(self):
        calls, events, stats = self._run(1, [["only.example"]])
        self.assertEqual(calls, ["1", "1"])
        self.assertEqual([r.host for r in stats.results], ["only.example"])
        self.assertEqual(stats.total, 1)
        init = next(event for event in events if event["event"] == fofatoto.EVENT_INIT)
        self.assertEqual(init["target_count"], 1)

    def test_limit_alone_sets_target_and_request_size(self):
        for limit, expected in ((0, 10), (9, 9), (4, 4), (10, 10), (30, 10)):
            with self.subTest(limit=limit):
                rows = [[f"h{i}.example"] for i in range(expected)]
                calls, events, stats = self._run(10, rows, max_size=limit)
                self.assertEqual(calls, ["1", str(expected)])
                self.assertEqual(len(stats.results), expected)
                self.assertEqual(stats.total_quota_used, expected + 1)
                for event in events:
                    self.assertNotIn("fill_percent", event)
                    self.assertNotIn("raw_target_count", event)
                    self.assertEqual(event["target_count"], expected)
                    self.assertEqual(event["total_estimated"], 10)
                self.assertEqual(events[-1]["event"], fofatoto.EVENT_DONE)

    def test_zero_total_still_skips_the_fetch(self):
        calls, events, stats = self._run(0, [])
        self.assertEqual(calls, ["1"])
        self.assertEqual(stats.results, [])
        self.assertEqual(stats.total, 0)
        self.assertEqual(stats.total_quota_used, 1)
        self.assertEqual([event["event"] for event in events], [fofatoto.EVENT_NO_MATCH])

    def test_actual_ratio_is_based_on_total_even_when_target_is_reached(self):
        _, events, stats = self._run(10, [["a.example"], ["b.example"]], max_size=2)
        self.assertEqual(len(stats.results), 2)
        with mock.patch.object(sys, "stdout", io.StringIO()) as output:
            callback = fofatoto.create_console_progress_callback()
            for event in events:
                callback(event)
        self.assertIn("实际获取比例 20.00%", output.getvalue())
        self.assertIn("目标: 2", output.getvalue())


class ExportLimitTest(unittest.TestCase):
    def test_limit_is_the_only_quantity_option(self):
        parser = fofatoto.build_parser()
        self.assertNotIn("--fill", parser.format_help())
        self.assertNotIn("覆盖率", parser.format_help())
        self.assertNotIn("fill", vars(parser.parse_args([])))
        self.assertEqual(fofatoto._cli_export_plan(parser.parse_args([])).max_size, 100)
        self.assertEqual(fofatoto._cli_export_plan(parser.parse_args(["-l", "max"])).max_size, 0)
        with mock.patch.object(sys, "stderr", io.StringIO()), self.assertRaises(SystemExit) as error:
            parser.parse_args(["sample", "--fill", "0.4"])
        self.assertEqual(error.exception.code, 2)

    def test_web_forms_send_only_limits_and_keep_progress(self):
        html = fofatoto.render_web_html()
        for name in ("exportFill", "batchFill", "fill_percent", "覆盖率"):
            self.assertNotIn(name, html)
        self.assertEqual(html.count("max_size:maxSize"), 2)
        self.assertIn('readExportLimit("exportMaxSize")', html)
        self.assertIn('readExportLimit("batchMaxSize")', html)
        self.assertIn('exportMetaItem("实际获取比例"', html)
        self.assertIn('id="exportPanelFill"', html)


class ExportTaskTest(unittest.TestCase):
    def setUp(self):
        self.manager = self.enterContext(_isolated_export_manager())

    def _add_task(self, **overrides):
        task = fofatoto.ExportTask(task_id=overrides.pop("task_id", "t1"), **overrides)
        self.assertTrue(self.manager.register(task))
        return task

    def test_running_task_guard(self):
        self.assertFalse(self.manager.busy())
        task = self._add_task()
        self.assertTrue(self.manager.busy())
        self.manager.cancel(task.task_id)
        self.assertFalse(self.manager.busy())

    def test_done_task_not_counted(self):
        self._add_task(status="done")
        self.assertFalse(self.manager.busy())

    def test_concurrent_submissions_share_one_slot(self):
        barrier = threading.Barrier(2)

        def submit(kind):
            barrier.wait(timeout=3)
            return self.manager.submit(fofatoto.ExportTask(kind, kind=kind), lambda: None, ())

        with mock.patch.object(self.manager, "_start_thread") as start, ThreadPoolExecutor(2) as pool:
            accepted = list(pool.map(submit, ("export", "batch")))
        self.assertEqual(sum(accepted), 1)
        start.assert_called_once()
        for kind, ok in zip(("export", "batch"), accepted):
            self.assertEqual(self.manager.snapshot(kind) is not None, ok)
        self.assertFalse(fofatoto._ExportTaskManager().busy())

    def test_cancel_releases_slot_and_late_callbacks_cannot_change_finished_task(self):
        self._add_task(task_id="old")
        on_progress = self.manager.progress_callback("old")
        handler = object.__new__(fofatoto.FofaWebHandler)
        handler._send_json = mock.Mock()
        handler._handle_cancel(urllib.parse.urlparse("/api/progress/cancel?task_id=old"))
        handler._send_json.assert_called_once_with({"success": True})
        self.assertTrue(self.manager.cancel_check("old")())
        self._add_task(task_id="new", kind="batch")
        artifact = mock.Mock()
        self.manager.finish("old", "done", fetched=2, artifact=artifact)
        snapshot = self.manager.snapshot("old")
        self.assertTrue(snapshot["partial"])
        on_progress({"event": fofatoto.EVENT_PROGRESS, "fetched": 9})
        self.manager.finish("old", "error", error="late")
        self.manager.cancel("old", discard=True)
        self.assertEqual(self.manager.snapshot("old"), snapshot)
        with self.manager.download("old") as result:
            self.assertEqual(result, ("done", artifact))
        self.assertTrue(self.manager.busy())
        self.assertEqual(self.manager.snapshot("new")["status"], "running")
        self.assertFalse(self.manager.cancel_check("new")())

    def test_cancelled_progress_keeps_single_and_batch_accounting_order(self):
        single = self._add_task()
        self.manager.cancel(single.task_id)
        batch = self._add_task(task_id="batch", kind="batch")
        self.manager.cancel(batch.task_id)
        single_event = self.manager.progress_callback(single.task_id)
        batch_event = self.manager.batch_progress_callback(batch.task_id, 2, 3, 4, 6)
        state = {"event": fofatoto.EVENT_PROGRESS, "fetched": 2, "total_quota_used": 3}
        for callback in (single_event, batch_event):
            with self.assertRaises(KeyboardInterrupt):
                callback(state)
        self.assertEqual((single.fetched, single.total_quota_used), (2, 3))
        self.assertEqual((batch.fetched, batch.total_quota_used), (0, 0))
        batch_event({**state, "event": fofatoto.EVENT_DONE})
        self.assertEqual((batch.fetched, batch.total_quota_used), (6, 9))
        self.manager.cancel(batch.task_id, discard=True)
        with self.assertRaises(KeyboardInterrupt):
            batch_event({"event": fofatoto.EVENT_DONE})

    def test_discard_cannot_be_reversed_and_removes_files_outside_lock(self):
        self._add_task()
        self.manager.cancel("t1", discard=True)
        self.manager.cancel("t1", discard=False)
        artifact = mock.Mock()
        artifact.close.side_effect = lambda: self.assertFalse(self.manager._lock.locked())
        self.manager.finish("t1", "done", fetched=1, artifact=artifact)
        artifact.close.assert_called_once_with()
        with self.manager.download("t1") as result:
            self.assertEqual(result, ("error", None))

    def test_download_checks_status_and_format_before_sending_outside_lock(self):
        handler = object.__new__(fofatoto.FofaWebHandler)
        handler._send_error = mock.Mock()
        handler._send_file = mock.Mock(side_effect=lambda *_: self.assertFalse(self.manager._lock.locked()))
        request = urllib.parse.urlparse("/api/export/download?task_id=t1")
        handler._handle_export_download(request)
        self.assertEqual(handler._send_error.call_args.args[1], 404)
        self._add_task()
        handler._handle_export_download(request)
        handler._send_error.assert_called_with("Export not ready", 404)
        artifact = mock.Mock()
        artifact.name = "test"
        artifact.render.side_effect = lambda *_: self.assertFalse(self.manager._lock.locked())
        self.manager.finish("t1", "done", artifact=artifact)
        handler._handle_export_download(urllib.parse.urlparse(request.geturl() + "&format=rows"))
        handler._send_error.assert_called_with("不支持的下载格式", 404)
        handler._send_file.assert_not_called()
        artifact.render.assert_not_called()
        handler._handle_export_download(request)
        handler._send_file.assert_called_once_with(mock.ANY, "test.csv")
        artifact.render.assert_called_once_with("csv", mock.ANY)
        self.assertTrue(handler._send_file.call_args.args[0].closed)

    def test_cleanup_timer_can_stop_and_restart_without_reusing_stop_signal(self):
        self.addCleanup(self.manager.stop_cleanup)
        self.manager.start_cleanup()
        first = self.manager._cleanup_thread
        self.manager.start_cleanup()
        self.assertIs(self.manager._cleanup_thread, first)
        self.manager.stop_cleanup()
        self.manager.start_cleanup()
        second = self.manager._cleanup_thread
        self.assertIsNot(first, second)
        first.join(timeout=2)
        self.assertFalse(first.is_alive())
        self.assertTrue(second.is_alive())
        self.manager.stop_cleanup()
        second.join(timeout=2)
        self.assertFalse(second.is_alive())

    def test_finish_export_task_sets_fields_and_finished_at(self):
        task = self._add_task()
        self.manager.finish("t1", "error", error="boom", progress=0.5)
        self.assertEqual(task.status, "error")
        self.assertEqual(task.error, "boom")
        self.assertEqual(task.progress, 0.5)
        self.assertGreater(task.finished_at, 0)

    def test_progress_snapshot_stops_elapsed_time_and_excludes_private_fields(self):
        task = self._add_task(created_at=100, fetched=1, artifact=mock.Mock())
        handler = object.__new__(fofatoto.FofaWebHandler)
        snapshots = []

        def capture(payload):
            self.assertFalse(self.manager._lock.locked())
            self.assertTrue(payload["success"])
            snapshots.append(payload["data"])

        handler._send_json = capture
        parsed = urllib.parse.urlparse("/api/progress?task_id=t1")
        with mock.patch.object(fofatoto.time, "time", return_value=105) as now:
            handler._handle_progress(parsed)
            now.return_value = 110
            self.manager.finish(task.task_id, "done", fetched=3, partial=True)
            now.return_value = 250
            handler._handle_progress(parsed)
        self.assertEqual(
            [(p["status"], p["elapsed_seconds"], p["fetched"], p["partial"]) for p in snapshots],
            [("running", 5, 1, False), ("done", 10, 3, True)],
        )
        for snapshot in snapshots:
            self.assertTrue({"artifact", "downloads", "cancelled", "discard"}.isdisjoint(snapshot))

    def test_start_export_thread_failure_finishes_task(self):
        # start() 抛错（如线程资源耗尽）时，已注册的 running 任务必须
        # 被置为终态，否则会永久卡住并发守卫
        task = fofatoto.ExportTask("t1")
        with mock.patch.object(
            fofatoto.threading.Thread, "start", side_effect=RuntimeError("no thread")
        ):
            with self.assertRaises(RuntimeError):
                self.manager.submit(task, lambda: None, ())
        self.assertEqual(task.status, "error")
        self.assertEqual(task.error, "任务线程启动失败")
        self.assertGreater(task.finished_at, 0)
        self.assertFalse(self.manager.busy())

    def test_cleanup_anchors_to_finished_at(self):
        # 运行超过 TTL 的长任务：完成后仍应保留满 30 分钟
        task = self._add_task(
            status="done", created_at=time.time() - 4000, finished_at=time.time() - 60
        )
        self.manager.cleanup()
        self.assertIsNotNone(self.manager.snapshot("t1"))
        task.finished_at = time.time() - 4000
        self.manager.cleanup()
        self.assertIsNone(self.manager.snapshot("t1"))

    def test_cleanup_removes_expired_and_files(self):
        artifact = fofatoto._prepare_web_export("fofa_export", [], "ip")
        self.addCleanup(artifact.close)
        self._add_task(status="done", created_at=time.time() - 4000, artifact=artifact)
        self.manager.cleanup()
        self.assertIsNone(self.manager.snapshot("t1"))
        self.assertTrue(artifact._source.closed)

    def test_expiry_during_download_closes_only_after_last_reader(self):
        artifact = mock.Mock()
        artifact.close.side_effect = lambda: self.assertFalse(self.manager._lock.locked())
        self._add_task(status="done", finished_at=time.time() - 4000, artifact=artifact)
        with self.manager.download("t1") as first:
            with self.manager.download("t1") as second:
                self.assertEqual(first, second)
                self.manager.cleanup()
                with self.manager.download("t1") as expired:
                    self.assertEqual(expired, (None, None))
            artifact.close.assert_not_called()
        artifact.close.assert_called_once_with()

    def test_cleanup_keeps_fresh_tasks(self):
        self._add_task(status="done", created_at=time.time())
        self.manager.cleanup()
        self.assertIsNotNone(self.manager.snapshot("t1"))


class SharedExportTest(unittest.TestCase):
    """用相同的模拟返回值检查命令行和后台任务的共同规则及入口差异。"""

    def setUp(self):
        self.handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
        self.client = mock.Mock(key="test-client-secret", account_name="test")
        self.pause = self.enterContext(mock.patch.object(fofatoto, "_sleep_interruptible"))
        self.stdout = self.enterContext(mock.patch.object(sys, "stdout", io.StringIO()))
        self.stderr = self.enterContext(mock.patch.object(sys, "stderr", io.StringIO()))
        self.write = self.enterContext(mock.patch.object(fofatoto, "_prepare_web_export"))
        self.export = self.enterContext(mock.patch.object(fofatoto, "export_results"))
        self.manager = self.enterContext(_isolated_export_manager())
        self.task_count = 0

    def _task(self, kind="batch"):
        self.task_count += 1
        task = fofatoto.ExportTask(task_id=f"shared-{kind}-{self.task_count}", kind=kind)
        self.assertTrue(self.manager.register(task))
        return task

    def _args(self, limit):
        return fofatoto.build_parser().parse_args([
            "example", "-l", str(limit or "max"), "-f", "host",
        ])

    def test_cli_single_cli_batch_and_web_batch_share_limit_boundary(self):
        for limit in (1, 10000, 10001, 0):
            with self.subTest(limit=limit):
                self.client.reset_mock()
                args = self._args(limit)
                deep = limit in (10001, 0)
                selected = self.client.search_all_efficient if deep else self.client.search
                other = self.client.search if deep else self.client.search_all_efficient
                selected.return_value = fofatoto.SearchStats(results=[make_result(host="example.test")])
                fofatoto.handle_single_mode(self.client, args)
                fofatoto.run_batch_search(self.client, ["example"], args)
                task = self._task()
                plan = fofatoto._ExportPlan(fields="host", max_size=limit)
                self.handler._run_batch_task(task.task_id, self.client, ["example"], plan)
                self.assertEqual(task.status, "done")
                other.assert_not_called()
                self.assertEqual(selected.call_count, 3)
                for call in selected.call_args_list:
                    self.assertEqual(call.args, ("example",))
                    self.assertEqual(call.kwargs["fields"], "host")
                    self.assertEqual(call.kwargs["max_size" if deep else "size"], limit)
                    if deep:
                        self.assertNotIn("fill_percent", call.kwargs)
                        self.assertTrue(callable(call.kwargs["progress_callback"]))
                self.assertTrue(callable(selected.call_args.kwargs["cancel_check"]))

    def test_web_explicit_deep_export_keeps_progress_and_probe_with_small_limit(self):
        client = fofatoto.FofaClient("https://example.invalid", "local-mock")
        self.handler._require_client = mock.Mock(return_value=client)
        self.handler._read_body = mock.Mock(return_value={
            "query": "example", "fields": "host", "max_size": 9, "full": True,
        })
        self.handler._send_json = mock.Mock()
        rows = [make_result(host=f"row-{i}.example") for i in range(9)]

        def run_inline(task_id, target, args):
            target(*args)

        with (
            mock.patch.object(fofatoto._export_manager, "_start_thread", run_inline),
            mock.patch.object(client, "search", side_effect=[
                fofatoto.SearchStats(total=10, results=rows[:1]),
                fofatoto.SearchStats(total=10, results=rows),
            ]) as requests,
        ):
            self.handler._handle_export()
        task_id = self.handler._send_json.call_args.args[0]["task_id"]
        task = self.manager.snapshot(task_id)
        self.assertEqual([call.kwargs["size"] for call in requests.call_args_list], [1, 9])
        for call in requests.call_args_list:
            self.assertTrue(call.kwargs["full"])
            self.assertTrue(callable(call.kwargs["cancel_check"]))
        self.assertEqual((task["status"], task["total_quota_used"]), ("done", 10))
        self.assertEqual((task["total_estimated"], task["target_count"], task["fetched"]), (10, 9, 9))
        self.write.assert_called_once_with("fofa_export", rows, "host")

    def test_cli_full_and_dedup_fields_apply_to_each_request_only(self):
        for limit in (2, 0):
            with self.subTest(limit=limit):
                args = self._args(limit)
                args.full, args.dedup = True, "ip,host"
                method = self.client.search if limit else self.client.search_all_efficient
                method.return_value = fofatoto.SearchStats(results=[make_result(host="example.test")])
                fofatoto.handle_single_mode(self.client, args)
                fofatoto.run_batch_search(self.client, [" example ", "", "other"], args)
                self.assertEqual([call.args[0] for call in method.call_args_list], ["example", "example", "other"])
                for call in method.call_args_list:
                    self.assertEqual(call.kwargs["fields"], "host,ip")
                    self.assertTrue(call.kwargs["full"])
                self.assertEqual(args.fields, "host")

    def test_batch_continues_after_provider_error_but_stops_at_partial_block(self):
        queries = ["first", "second", "skipped"]
        row = make_result(host="example.test")
        partial = fofatoto.SearchStats(results=[row], total_quota_used=3)
        partial.mark_partial(fofatoto.QueryError(fofatoto.ErrorKind.BLOCKED, "stop " + self.client.key))
        for web in (False, True):
            with self.subTest(web=web):
                self.client.reset_mock()
                self.pause.reset_mock()
                self.client.search.side_effect = [fofatoto.FofaAPIError("failed " + self.client.key), partial]
                if web:
                    task = self._task()
                    plan = fofatoto._ExportPlan(fields="host", max_size=1)
                    self.handler._run_batch_task(task.task_id, self.client, queries, plan)
                    self.assertEqual((task.status, task.partial, task.failed_count), ("done", True, 1))
                    self.assertEqual((task.current_target, task.fetched, task.total_quota_used), (2, 1, 3))
                    self.write.assert_called_once_with("fofa_batch", [row], "host")
                    message = task.message
                else:
                    rows = fofatoto.run_batch_search(self.client, queries, self._args(1))
                    self.assertEqual(rows, [row])
                    self.assertIn("failed", self.stdout.getvalue())
                    message = self.stderr.getvalue()
                self.pause.assert_called_once_with(2, self.client.search.call_args.kwargs["cancel_check"])
                self.assertEqual(self.client.search.call_count, 2)
                self.assertIn("stop", message)
                self.assertNotIn(self.client.key, message + self.stdout.getvalue())

    def test_cli_handles_unexpected_target_error_web_fails_task(self):
        queries = ["first", "second"]
        row = make_result(host="example.test")
        error = RuntimeError("unexpected " + self.client.key + " test-web-secret")
        self.client.search.side_effect = [error, fofatoto.SearchStats(results=[row])]
        self.assertEqual(fofatoto.run_batch_search(self.client, queries, self._args(1)), [row])
        self.assertNotIn(self.client.key, self.stdout.getvalue())
        self.client.reset_mock()
        self.client.search.side_effect = error
        task = self._task()
        plan = fofatoto._ExportPlan(fields="host", max_size=1)
        self.handler._run_batch_task(task.task_id, self.client, queries, plan, "test-web-secret")
        self.client.search.assert_called_once()
        self.assertEqual(task.status, "error")
        self.assertIn("unexpected", task.error)
        self.assertNotIn(self.client.key, task.error)
        self.assertNotIn("test-web-secret", task.error)
        self.write.assert_not_called()

    def test_interrupt_propagates_in_cli_but_cancel_before_first_web_target_writes_nothing(self):
        self.client.search.side_effect = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            fofatoto.run_batch_search(self.client, ["first"], self._args(1))
        self.client.reset_mock()
        task = self._task()
        self.manager.cancel(task.task_id)
        plan = fofatoto._ExportPlan(fields="host", max_size=1)
        self.handler._run_batch_task(task.task_id, self.client, ["first"], plan)
        self.client.search.assert_not_called()
        self.write.assert_not_called()
        self.assertEqual((task.status, task.error), ("error", "已取消"))

    def test_cli_batch_empty_or_all_failed_keeps_exit_code_and_skips_writing(self):
        for outcome in (fofatoto.SearchStats(), fofatoto.FofaAPIError("failed")):
            with (
                self.subTest(outcome=type(outcome).__name__),
                mock.patch.object(fofatoto, "load_batch_targets", return_value=["one", "two"]),
            ):
                args = self._args(10)
                args.batch_file = "unused"
                self.client.search.side_effect = [outcome, outcome]
                with self.assertRaises(SystemExit) as exit_code:
                    fofatoto.handle_batch_mode(self.client, args)
                self.assertEqual(exit_code.exception.code, 0)
                self.export.assert_not_called()

    def test_web_routes_share_parameter_defaults_and_only_one_task_slot(self):
        self.handler._require_client = mock.Mock(return_value=self.client)
        self.handler._send_json = mock.Mock()
        self.handler._read_body = mock.Mock(return_value={
            "query": "sample", "base_query": "{}", "targets": ["sample"],
            "max_size": -4, "full": True,
        })
        self.client.search_all_efficient.return_value = fofatoto.SearchStats()
        with mock.patch.object(fofatoto._export_manager, "_start_thread") as start:
            for first, second in (("export", "batch"), ("batch", "export")):
                with self.subTest(first=first):
                    start.reset_mock()
                    self.client.reset_mock()
                    getattr(self.handler, "_handle_" + first)()
                    task_id, run, args = start.call_args.args
                    self.assertEqual(self.manager.snapshot(task_id)["kind"], first)
                    getattr(self.handler, "_handle_" + second)()
                    start.assert_called_once()
                    self.assertIn("已有导出任务", self.handler._send_json.call_args.args[0]["error"])
                    run(*args)
                    self.assertEqual(self.manager.snapshot(task_id)["status"], "done")
                    options = self.client.search_all_efficient.call_args.kwargs
                    self.assertEqual(options["max_size"], 0)
                    self.assertNotIn("fill_percent", options)
                    self.assertEqual(options["fields"], fofatoto.DEFAULT_FIELDS)
                    self.assertIs(options["full"], first == "export")


class BatchPerTargetLimitTest(unittest.TestCase):
    def setUp(self):
        self.manager = self.enterContext(_isolated_export_manager())

    def _run(
        self, task_id, max_size, search_side_effect=None, deep_side_effect=None,
        sleep_side_effect=None, write_error=None,
    ):
        client = mock.Mock()
        if search_side_effect is not None:
            client.search.side_effect = search_side_effect
        if deep_side_effect is not None:
            client.search_all_efficient.side_effect = deep_side_effect
        handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
        self.task = fofatoto.ExportTask(task_id=task_id, kind="batch")
        self.assertTrue(self.manager.register(self.task))
        write_mock = mock.Mock(side_effect=write_error)
        with (
            mock.patch.object(fofatoto, "_prepare_web_export", write_mock),
            mock.patch.object(fofatoto, "_sleep_interruptible", side_effect=sleep_side_effect),
        ):
            handler._run_batch_task(
                task_id,
                client,
                ["host=a.com", "host=b.com"],
                fofatoto._ExportPlan(fields="ip,port", max_size=max_size),
            )
        self.write_mock = write_mock
        return client

    def _stats(self, query):
        return fofatoto.SearchStats(
            total=5000,
            unique_ips=1,
            results=[make_result(host=query, ip="1.1.1.1")],
        )

    def test_cap_within_single_request_uses_search(self):
        seen = []

        def fake_search(query, size=100, **kwargs):
            seen.append((query, size))
            return self._stats(query)

        client = self._run("batch-cap", 100, search_side_effect=fake_search)
        self.assertEqual(seen, [("host=a.com", 100), ("host=b.com", 100)])
        client.search_all_efficient.assert_not_called()
        task = self.task
        self.assertEqual(task.status, "done")
        self.assertEqual(task.fetched, 2)

    def test_unlimited_uses_deep_export(self):
        seen = []

        def fake_deep(query, max_size=0, **kwargs):
            seen.append((query, max_size))
            return self._stats(query)

        client = self._run("batch-deep", 0, deep_side_effect=fake_deep)
        self.assertEqual(seen, [("host=a.com", 0), ("host=b.com", 0)])
        client.search.assert_not_called()

    def test_all_api_errors_finish_error_without_files(self):
        def fake_search(query, size=100, **kwargs):
            raise fofatoto.FofaAPIError("API 错误")

        self._run("batch-all-fail", 100, search_side_effect=fake_search)
        task = self.task
        self.assertEqual(task.status, "error")
        self.assertEqual(task.error, "全部目标查询失败")
        self.assertEqual(task.failed_count, 2)
        self.assertEqual(task.fetched, 0)
        self.assertFalse(task.partial)
        self.assertIsNone(task.artifact)
        self.write_mock.assert_not_called()

    def test_budget_stop_ends_web_batch_and_preserves_partial_results(self):
        blocked = fofatoto.FofaQueryBlocked("FOFA 额度不足")
        client = self._run("blocked", 100, search_side_effect=blocked)
        client.search.assert_called_once()
        self.write_mock.assert_not_called()
        task = self.task
        self.assertEqual((task.status, task.error), ("error", str(blocked)))
        partial = self._stats("mock")
        partial.partial = True
        partial.partial_error = "FOFA 报告本次涉及 F 点"
        client = self._run("partial", 0, deep_side_effect=[partial])
        client.search_all_efficient.assert_called_once()
        self.write_mock.assert_called_once()
        task = self.task
        self.assertEqual((task.status, task.fetched, task.partial), ("done", 1, True))
        self.assertEqual(task.message, partial.partial_error)

    def test_some_api_errors_mark_partial_and_keep_rows(self):
        def fake_search(query, size=100, **kwargs):
            if query == "host=a.com":
                raise fofatoto.FofaAPIError("API 错误")
            return self._stats(query)

        self._run("batch-partial", 100, search_side_effect=fake_search)
        task = self.task
        self.assertEqual(task.status, "done")
        self.assertTrue(task.partial)
        self.assertEqual(task.failed_count, 1)
        self.assertEqual(task.fetched, 1)
        self.write_mock.assert_called_once()

    def test_empty_success_still_finishes_done(self):
        def fake_search(query, size=100, **kwargs):
            return fofatoto.SearchStats(total=0, unique_ips=0, results=[])

        self._run("batch-empty-ok", 100, search_side_effect=fake_search)
        task = self.task
        self.assertEqual(task.status, "done")
        self.assertFalse(task.partial)
        self.assertEqual(task.failed_count, 0)
        self.write_mock.assert_called_once()

    def test_api_error_mixed_with_empty_success_is_partial(self):
        def fake_search(query, size=100, **kwargs):
            if query == "host=a.com":
                raise fofatoto.FofaAPIError("API 错误")
            return fofatoto.SearchStats(total=0, unique_ips=0, results=[])

        self._run("batch-mixed-empty", 100, search_side_effect=fake_search)
        task = self.task
        self.assertEqual(task.status, "done")
        self.assertTrue(task.partial)
        self.assertEqual(task.failed_count, 1)
        self.assertEqual(task.fetched, 0)
        self.assertEqual(task.error, "")
        self.write_mock.assert_called_once()

    def test_single_request_batch_accumulates_quota(self):
        def search(query, **kwargs):
            count = 3 if query == "host=a.com" else 2
            return fofatoto.SearchStats(
                results=[make_result(host=f"{query}-{i}") for i in range(count)],
                total_quota_used=count,
            )

        self._run("batch-single-quota", 100, search_side_effect=search)
        task = self.task
        self.assertEqual(task.total_quota_used, 5)
        self.assertEqual(task.fetched, 5)

    def test_deep_batch_progress_and_final_quota_accumulate(self):
        observed = []

        def deep(query, progress_callback, **kwargs):
            quota = 2 if query == "host=a.com" else 3
            progress_callback({
                "event": fofatoto.EVENT_PROGRESS,
                "fetched": 1,
                "target_count": 1,
                "total_quota_used": quota,
            })
            task = self.task
            observed.append((task.current_target, task.progress, task.total_quota_used))
            return fofatoto.SearchStats(
                results=[make_result(host=query)], total_quota_used=quota,
            )

        self._run("batch-deep-quota", 0, deep_side_effect=deep)
        self.assertEqual(observed, [(1, 0.5, 2), (2, 0.99, 5)])
        self.assertEqual(self.task.total_quota_used, 5)

    def test_empty_deep_target_includes_probe_quota(self):
        def deep(query, **kwargs):
            if query == "host=a.com":
                return fofatoto.SearchStats(total_quota_used=1)
            return fofatoto.SearchStats(
                results=[make_result(host=query)], total_quota_used=2,
            )

        self._run("batch-empty-quota", 0, deep_side_effect=deep)
        self.assertEqual(self.task.total_quota_used, 3)

    def test_failed_target_keeps_completed_target_quota(self):
        def search(query, **kwargs):
            if query == "host=b.com":
                raise fofatoto.FofaAPIError("API 错误")
            return fofatoto.SearchStats(
                results=[make_result(host=query)], total_quota_used=1,
            )

        self._run("batch-failed-quota", 100, search_side_effect=search)
        task = self.task
        self.assertTrue(task.partial)
        self.assertEqual(task.total_quota_used, 1)

    def test_partial_deep_target_marks_whole_batch_partial(self):
        def deep(query, **kwargs):
            stats = self._stats(query)
            stats.partial = query == "host=a.com"
            return stats

        self._run("batch-deep-partial", 0, deep_side_effect=deep)
        task = self.task
        self.assertEqual(task.status, "done")
        self.assertTrue(task.partial)
        self.assertEqual(task.fetched, 2)
        self.assertEqual(task.failed_count, 0)

    def test_cancel_during_final_target_honors_save_and_discard(self):
        for discard in (False, True):
            with self.subTest(discard=discard):
                task_id = f"batch-final-cancel-{discard}"

                def search(query, **kwargs):
                    if query == "host=b.com":
                        self.manager.cancel(task_id, discard=discard)
                    return fofatoto.SearchStats(
                        results=[make_result(host=query)], total_quota_used=1,
                    )

                self._run(task_id, 100, search_side_effect=search)
                task = self.task
                self.assertEqual(task.total_quota_used, 2)
                if discard:
                    self.assertEqual(task.status, "error")
                    self.assertEqual(task.error, "已取消")
                    self.assertIsNone(task.artifact)
                    self.write_mock.assert_not_called()
                else:
                    self.assertEqual(task.status, "done")
                    self.assertTrue(task.partial)
                    self.assertEqual(task.fetched, 2)
                    self.write_mock.assert_called_once()

    def test_cancelled_batch_write_failure_finishes_task(self):
        self._run(
            "batch-cancel-write-fail", 100,
            search_side_effect=lambda query, **kwargs: self._stats(query),
            sleep_side_effect=KeyboardInterrupt(), write_error=OSError("disk full"),
        )
        task = self.task
        self.assertEqual(task.status, "error")
        self.assertIn("disk full", task.error)
        self.assertGreater(task.finished_at, 0)
        self.assertFalse(self.manager.busy())


class ExportCancellationTest(unittest.TestCase):
    def test_cancel_during_file_write_honors_save_and_discard(self):
        manager = self.enterContext(_isolated_export_manager())
        for kind in ("export", "batch"):
            for has_results, discard in ((True, False), (True, True), (False, False)):
                with self.subTest(kind=kind, has_results=has_results, discard=discard):
                    task_id = f"write-cancel-{kind}-{has_results}-{discard}"
                    task = fofatoto.ExportTask(task_id=task_id, kind=kind)
                    self.assertTrue(manager.register(task))
                    client = mock.Mock()
                    client.search_all_efficient.return_value = fofatoto.SearchStats(
                        results=[make_result(host="a.example")] if has_results else [],
                        total_quota_used=2,
                    )
                    handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
                    artifact = mock.Mock()

                    def write(*args):
                        manager.cancel(task_id, discard=discard)
                        return artifact

                    with mock.patch.object(fofatoto, "_prepare_web_export", write):
                        plan = fofatoto._ExportPlan(fields="host", max_size=0, force_deep=kind == "export")
                        if kind == "export":
                            handler._run_export_task(task_id, client, "q", plan)
                        else:
                            handler._run_batch_task(task_id, client, ["q"], plan)
                    self.assertEqual(task.total_quota_used, 2)
                    if discard or not has_results:
                        self.assertEqual(task.status, "error")
                        self.assertEqual(task.error, "已取消")
                        self.assertIsNone(task.artifact)
                        artifact.close.assert_called_once_with()
                    else:
                        self.assertEqual(task.status, "done")
                        self.assertTrue(task.partial)
                        artifact.close.assert_not_called()
                        self.assertIs(task.artifact, artifact)


class BatchTargetNormalizeTest(unittest.TestCase):
    def _handle(self, targets):
        handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
        sent = {}
        holder = {}
        handler._require_client = mock.Mock(
            return_value=fofatoto.FofaClient("https://fofa.info", "batch-test-key")
        )
        handler._read_body = mock.Mock(
            return_value={
                "base_query": 'host="{}"',
                "targets": targets,
                "placeholder": "{}",
            }
        )
        handler._send_json = mock.Mock(
            side_effect=lambda data, status=200: sent.update(data)
        )
        handler._send_error = mock.Mock(
            side_effect=lambda error, status=200, data=None: sent.update(
                error=str(error)
            )
        )

        def fake_start(task_id, target, args):
            holder["task_id"] = task_id
            holder["args"] = args

        self.manager = self.enterContext(_isolated_export_manager())
        with mock.patch.object(fofatoto._export_manager, "_start_thread", fake_start):
            handler._handle_batch()
        return sent, holder

    def test_handle_batch_trims_and_drops_comments_before_expand(self):
        sent, holder = self._handle(
            ["  a.com  ", "# comment", "", "   ", "b.com"]
        )
        self.assertTrue(sent.get("success"))
        self.assertEqual(
            holder["args"][2], ['host="a.com"', 'host="b.com"']
        )
        task = self.manager.snapshot(sent["task_id"])
        self.assertEqual(task["total_targets"], 2)

    def test_handle_batch_rejects_comment_only_targets(self):
        sent, holder = self._handle(["# comment", "  ", ""])
        self.assertEqual(sent.get("error"), "Base query and targets required")
        self.assertNotIn("args", holder)


class ExporterTest(unittest.TestCase):
    def test_cli_and_web_write_identical_files_with_distinct_path_policies(self):
        rows = [
            make_result(host="first.test", ip="192.0.2.1", title="包含,逗号"),
            make_result(host="first.test", ip="192.0.2.1", title="包含,逗号"),
            make_result(host="second.test", ip="192.0.2.2", title="第二行"),
        ]
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(sys, "stdout", io.StringIO()) as out:
            root = Path(directory)
            args = fofatoto.build_parser().parse_args([
                "-f", "host,ip,title", "-csv", "-txt", "-json", "-o", str(root / "cli.any"),
            ])
            existing = root / "cli.csv"
            existing.write_bytes(b"keep")
            fofatoto.export_results(rows, args)
            self.assertEqual(existing.read_bytes(), b"keep")
            self.assertEqual([line.split(": ")[0] for line in out.getvalue().splitlines()],
                             ["[+] 已导出 CSV", "[+] 已导出 TXT", "[+] 已导出 JSON"])
            web = fofatoto._prepare_web_export("fofa_export", rows, args.fields)
            self.addCleanup(web.close)
            for fmt, name in (("csv", "cli_1.csv"), ("txt", "cli.txt"), ("json", "cli.json")):
                stream = io.BytesIO()
                web.render(fmt, stream)
                self.assertEqual((root / name).read_bytes(), stream.getvalue())
            self.assertEqual(len(json.loads((root / "cli.json").read_text(encoding="utf-8"))), 2)
            args.output, args.csv, args.txt = str(root / "single.JSON"), False, False
            fofatoto.export_results(rows, args)
            self.assertIn("single.JSON", [path.name for path in root.iterdir()])

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.tmpdir = Path(self._tmpdir.name)
        self.results = [
            make_result(host="a.com", ip="1.1.1.1", port="80", protocol="http"),
            make_result(host="b.com", ip="2.2.2.2", port="443", protocol="https"),
        ]

    def test_export_csv_roundtrip(self):
        out = self.tmpdir / "x.csv"
        n = fofatoto.Exporter(self.results, fields="host,ip").export_csv(out)
        self.assertEqual(n, 2)
        text = out.read_text(encoding="utf-8-sig")
        lines = text.strip().splitlines()
        self.assertEqual(lines[0], "host,ip")
        self.assertEqual(lines[1], "a.com,1.1.1.1")

    def test_export_json_requested_fields(self):
        out = self.tmpdir / "x.json"
        fofatoto.Exporter(self.results, fields="host,ip").export_json(out)
        data = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(data, [
            {"host": "a.com", "ip": "1.1.1.1"},
            {"host": "b.com", "ip": "2.2.2.2"},
        ])

    def test_export_json_url_synthesis(self):
        out = self.tmpdir / "x.json"
        fofatoto.Exporter(self.results, fields="url").export_json(out)
        data = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(data[0]["url"], "http://a.com")
        self.assertEqual(data[1]["url"], "https://b.com")

    def test_export_txt_ip_mode(self):
        out = self.tmpdir / "x.txt"
        n = fofatoto.Exporter(self.results, fields="ip").export_txt(out)
        self.assertEqual(n, 2)
        self.assertEqual(out.read_text(encoding="utf-8"), "1.1.1.1\n2.2.2.2\n")

    def test_export_txt_domain_mode(self):
        out = self.tmpdir / "x.txt"
        r = make_result(host="cdn.example", domain="example.com")
        n = fofatoto.Exporter([r], fields="domain").export_txt(out)
        self.assertEqual(n, 1)
        self.assertEqual(out.read_text(encoding="utf-8"), "example.com\n")

    def test_export_txt_url_mode(self):
        out = self.tmpdir / "x.txt"
        n = fofatoto.Exporter(self.results, fields="host,ip,port").export_txt(out)
        self.assertEqual(n, 2)
        self.assertEqual(
            out.read_text(encoding="utf-8"), "http://a.com\nhttps://b.com\n"
        )

    def test_export_empty_results(self):
        out = self.tmpdir / "e.json"
        self.assertEqual(fofatoto.Exporter([], fields="ip").export_json(out), 0)
        self.assertEqual(out.read_text(encoding="utf-8"), "[]\n")


class WebHtmlRenderTest(unittest.TestCase):
    def test_placeholders_substituted(self):
        html = fofatoto.render_web_html()
        for ph in (
            "__APP_VERSION__",
            "__GITHUB_URL__",
            "__FIELD_CATEGORIES_JSON__",
            "__DEFAULT_FIELDS_JSON__",
            "__HUNTER_FIELD_CATEGORIES_JSON__",
            "__HUNTER_DEFAULT_FIELDS_JSON__",
            "__AGGREGATE_FIELD_CATEGORIES_JSON__",
            "__AGGREGATE_DEFAULT_FIELDS_JSON__",
            "__FOFA_PREVIEW_OPTIONS__",
            "__HUNTER_PREVIEW_OPTIONS__",
            "__AGGREGATE_PREVIEW_OPTIONS__",
            "__HUNTER_TIME_RANGE_OPTIONS__",
            "__WEB_RULES_JSON__",
            "__WEB_QUERY_FIELDS_JSON__",
            "__COUNTRY_ZH_TO_CODE_JSON__",
            "__REGION_ZH_TO_EN_JSON__",
            "__CITY_ZH_TO_EN_JSON__",
        ):
            self.assertNotIn(ph, html)
        self.assertIn(f"v{fofatoto.APP_VERSION}", html)
        self.assertIn("var fieldCategories=", html)
        self.assertIn("function escAttr", html)
        self.assertIn("function sortValueCompare", html)
        self.assertIn('col==="status_code"?"status":col', html)
        self.assertNotIn('col==="source"?"来源"', html)
        self.assertIn(".src-badge{display:inline-block;width:48px;text-align:center;", html)
        self.assertIn('"FOFA / Hunter":["both","双源"]', html)
        self.assertIn(".src-badge.both{", html)
        self.assertNotIn("src-sep", html)
        self.assertIn("::-webkit-scrollbar{width:8px;height:8px;", html)
        self.assertIn("@supports not selector(::-webkit-scrollbar){*{scrollbar-width:thin;", html)
        self.assertNotIn("border-radius:2px 2px 0 0;scrollbar-width:thin", html)
        self.assertIn('field==="source"&&td.classList.contains("src-cell")?(td.getAttribute("title")', html)
        popup_start = html.index('id="settingsPopup"')
        popup_end = html.index('id="logoutBtn"', popup_start)
        self.assertNotIn("accountSession.reload", html[popup_start:popup_end])
        for select_id in ("instantHunterSize", "instantAggregateSize"):
            s_at = html.index(f'id="{select_id}"')
            s_end = html.index("</select>", s_at)
            snippet = html[s_at:s_end]
            self.assertIn('<option value="10" selected>', snippet)
            for opt in ("10", "20", "50", "100", "200", "500", "1000", "2000"):
                self.assertIn(f'value="{opt}"', snippet)
            self.assertNotIn('value="5000"', snippet)
            self.assertNotIn('value="10000"', snippet)
        self.assertIn(".query-loading[hidden]{display:none}", html)
        self.assertIn('id="queryLoadingText"', html)
        self.assertIn('id="cancelPreviewBtn"', html)
        self.assertIn("function cancelInstantSearch()", html)
        popup_snippet = html[popup_start:popup_end]
        self.assertIn('id="instantHunterTimeRange"', popup_snippet)
        self.assertIn("data-hunter-preview", popup_snippet)
        self.assertIn('<option value="1m" selected>一个月</option>', popup_snippet)
        self.assertIn('<option value="6m">半年</option>', popup_snippet)
        self.assertIn('<option value="1y">一年</option>', popup_snippet)
        self.assertNotIn("可能消耗权益积分", popup_snippet)
        self.assertNotIn("settings-hint", html)
        for marker in (
            "QUERY_FIELDS[searchFormProvider][field]?.[queryEditorSyntax]",
            "function bindFieldDragSource(",
            "updateFieldDragTooltips()",
            "unsupportedDragFieldMessage(",
            "function normalizeCacheQuery(",
            "async function resolvePreviewCacheKey(",
            "fofa_icon_pairs",
        ):
            self.assertIn(marker, html)
        self.assertIn("title=\"'+escAttr(h.query)+'\"", fofatoto.WEB_HTML_TEMPLATE)
        self.assertNotIn("title=\"'+escHtml(h.query)+'\"", fofatoto.WEB_HTML_TEMPLATE)
        # 剩余查询为 0 必须显示 0（本地计次扣减后 0 更常见），不能 || 成 N/A
        self.assertIn('escHtml(accountValueText(d.remain_api_query))', fofatoto.WEB_HTML_TEMPLATE)
        self.assertNotIn('d.remain_api_query||"N/A"', fofatoto.WEB_HTML_TEMPLATE)
        self.assertIn("escHtml(vipText)", fofatoto.WEB_HTML_TEMPLATE)
        # 批量模式与深度导出共用 exportPanel；只认 export 时面板会被 updateLayout 藏掉
        self.assertIn(
            '(currentMode==="export"||currentMode==="batch")&&panel.classList.contains("show")',
            fofatoto.WEB_HTML_TEMPLATE,
        )
        self.assertIn('id="batchMaxSize"', fofatoto.WEB_HTML_TEMPLATE)
        self.assertIn("max_size:maxSize", fofatoto.WEB_HTML_TEMPLATE)

    def test_query_column_mapping_uses_canonical_syntax_and_preserves_native_exceptions(self):
        html = fofatoto.render_web_html()
        fields, _ = json.JSONDecoder().raw_decode(html.split("var QUERY_FIELDS=", 1)[1])
        self.assertEqual(set(fields["hunter"]), fofatoto.HUNTER_FIELD_NAMES - {"updated_at", "is_risk_protocol"})
        self.assertEqual(set(fields["aggregate"]), set(fofatoto.AGGREGATE_FIELD_MAP) - {
            "component", "company", "updated_at",
        })
        self.assertEqual(
            set(fields["fofa"]),
            (set(fields["aggregate"]) - {"status_code"}) | {"host", "asn", "jarm", "cname", "link", "product", "product_category"},
        )
        for provider in ("fofa", "hunter", "aggregate"):
            for column, names in fields[provider].items():
                with self.subTest(provider=provider, column=column):
                    if "fofa" in names and "hunter" in names:
                        rule = fofatoto._QUERY_FIELDS_BY_SYNTAX["fofa"][names["fofa"]]
                        self.assertEqual(names["hunter"], rule.hunter)
                    elif "hunter" in names:
                        self.assertEqual(provider, "hunter")
                    else:
                        self.assertEqual(provider, "fofa")
        for provider in ("fofa", "hunter", "aggregate"):
            self.assertEqual(fields[provider]["domain"], {"fofa": "domain", "hunter": "domain.suffix"})
        for provider in ("hunter", "aggregate"):
            self.assertEqual(fields["pick"][provider]["domain"], {"fofa": "host", "hunter": "domain"})
            self.assertEqual(fields[provider]["status_code"]["hunter"], "header.status_code")
        self.assertEqual(fields["hunter"]["component"], {"hunter": "app.name"})
        self.assertEqual(fields["hunter"]["asset_tag"], {"hunter": "web.tag"})
        self.assertEqual(fields["hunter"]["company"], {"hunter": "icp.name"})
        self.assertEqual(fields["hunter"]["icp_exception"], {"hunter": "icp.is_exception"})
        self.assertEqual(fields["fofa"]["jarm"], {"fofa": "jarm", "hunter": "tls-jarm.hash"})
        self.assertEqual(fields["fofa"]["cname"], {"fofa": "cname", "hunter": "cname_target"})
        self.assertEqual(fields["fofa"]["product_category"], {"fofa": "category"})
        self.assertEqual(set(fields["booleans"]), {
            "is_web", "icp.is_exception", "cert.is_expired", "is_ipv6", "is_domain",
        })

    def test_sort_filter_and_export_share_view_and_keep_original_stats(self):
        src = fofatoto.WEB_HTML_TEMPLATE
        self.assertIn("preview=createPreviewState(data,fromCache)", src)
        self.assertIn("var rows=data?.results?.slice()||[]", src)
        self.assertIn("preview.view=filteredPreviewRows()", src)
        self.assertIn("var data=preview.data,rows=preview.view,cols=preview.columns", src)
        self.assertIn('previewStat("总计",data.total||0,"accent",!preview.cached&&data.provider==="hunter"', src)
        self.assertIn("var src=preview.view,cols=preview.columns", src)
        clear = src[src.index("function clearResults()"):src.index("function updateShellHeight()")]
        self.assertIn("preview=createPreviewState()", clear)
        self.assertNotIn("previewRequest", clear)

    def test_preview_cache_checks_each_source_on_read_and_write(self):
        src = fofatoto.WEB_HTML_TEMPLATE
        policy = src[src.index("function canCachePreview("):src.index("function createPreviewCache(")]
        self.assertIn('["fofa","hunter"].every(', policy)
        self.assertIn("complete(provider,source.total,source.returned)", policy)
        self.assertIn("returned>0||total===0", policy)
        self.assertIn("canCachePreview(data,entry.fofaValidated)", src)
        self.assertIn("if(!canCachePreview(data.data,true))", src)

    def test_export_and_batch_share_serial_progress_polling(self):
        src = fofatoto.WEB_HTML_TEMPLATE
        self.assertIn('return submitExport("export",', src)
        self.assertIn('return submitExport("batch",', src)
        self.assertIn("await pollProgress(job)", src)
        poll = src[src.index("async function pollProgress("):src.index("function showCancelAction(")]
        self.assertNotIn("setInterval(", poll)
        self.assertIn("while(activeExport===job)", poll)
        self.assertIn('await fetch("/api/progress?task_id="+encodeURIComponent(job.id))', poll)
        parsed = poll.index("await response.json()")
        applied = poll.index("updateExportPanel(")
        self.assertIn("if(activeExport!==job)return", poll[parsed:applied])
        self.assertIn('if(d.status==="done")downloadTaskId=job.id', poll)
        self.assertIn('if(d.status!=="running")', poll[applied:])

    def test_batch_client_trims_and_skips_comments(self):
        src = fofatoto.WEB_HTML_TEMPLATE
        self.assertIn(
            '.map(function(l){return l.trim()}).filter(function(l){return l&&l.charAt(0)!=="#"})',
            src,
        )
        self.assertNotIn(
            '.filter(function(l){return l.trim()})',
            src,
        )
        self.assertIn(
            'if(!targetLines.length){showMessage("error","请输入批量目标");return}',
            src,
        )

    def test_preview_options_and_url_rules_follow_backend_constants(self):
        with (
            mock.patch.object(fofatoto, "HUNTER_PREVIEW_DEFAULT_SIZE", 25),
            mock.patch.object(fofatoto, "HUNTER_PREVIEW_MAX_SIZE", 650),
            mock.patch.object(fofatoto, "HUNTER_PAGE_MAX_SIZE", 75),
        ):
            html = fofatoto.render_web_html()
            for provider, element, default, maximum in (
                ("fofa", "instantSize", 100, 10000),
                ("hunter", "instantHunterSize", 25, 650),
                ("aggregate", "instantAggregateSize", 25, 650),
            ):
                select = html.split(f'<select id="{element}">', 1)[1].split("</select>", 1)[0]
                options = re.findall(r'<option value="(\d+)"( selected)?>', select)
                self.assertEqual([int(v) for v, selected in options if selected], [default])
                self.assertEqual(max(int(v) for v, _ in options), maximum)
                for value in (None, "bad", float("inf")):
                    self.assertEqual(fofatoto._preview_size(value, provider), default)
                self.assertEqual(fofatoto._preview_size(-1, provider), 1)
                self.assertEqual(fofatoto._preview_size("99999", provider), maximum)
            rules, _ = json.JSONDecoder().raw_decode(html.split("var WEB_RULES=", 1)[1])
            self.assertEqual(rules["hunterPageSize"], 75)
            self.assertEqual(rules["hunterTimeRangeDefault"], fofatoto.HUNTER_TIME_RANGE_DEFAULT)
            self.assertIn("params.size>WEB_RULES.hunterPageSize", html)
            self.assertEqual(rules["httpsPorts"], ["443", "8443", "4443"])
            self.assertEqual(rules["defaultPorts"], {"http": "80", "https": "443"})
        custom_ranges = (("1m", "一个月", None), ("6m", "半年", 179), ("1y", "一年", 364))
        with (
            mock.patch.object(fofatoto, "HUNTER_TIME_RANGE_DEFAULT", "6m"),
            mock.patch.object(fofatoto, "HUNTER_TIME_RANGES", custom_ranges),
        ):
            html = fofatoto.render_web_html()
            select = html.split('<select id="instantHunterTimeRange"', 1)[1].split("</select>", 1)[0]
            self.assertIn('<option value="6m" selected>半年</option>', select)
            rules, _ = json.JSONDecoder().raw_decode(html.split("var WEB_RULES=", 1)[1])
            self.assertEqual(rules["hunterTimeRangeDefault"], "6m")
            self.assertEqual(fofatoto._normalize_hunter_time_range(None), "6m")
            self.assertEqual(fofatoto._normalize_hunter_time_range(""), "6m")

    def test_icon_pair_limit_and_patterns_come_from_backend(self):
        with mock.patch.object(fofatoto, "_ICON_PAIR_LIMIT", 1):
            html = fofatoto.render_web_html()
            rules, _ = json.JSONDecoder().raw_decode(html.split("var WEB_RULES=", 1)[1])
            self.assertEqual(rules["iconPairs"], {
                "limit": 1,
                "hashPattern": fofatoto._ICON_HASH_RE.pattern,
                "md5Pattern": fofatoto._ICON_MD5_RE.pattern,
            })
            forward, reverse = fofatoto._normalize_icon_pairs({"1": "a" * 32, "2": "b" * 32})
            self.assertEqual(forward, {"1": "a" * 32})
            self.assertEqual(reverse, {"a" * 32: "1"})

    def test_web_links_use_build_url_helper(self):
        """表格链接与即时预览 TXT 走同一个 buildUrl，规则与 Python build_url 对齐。"""
        src = fofatoto.WEB_HTML_TEMPLATE
        helper_at = src.find("function buildUrl(")
        rows_at = src.find("function buildRowsHtml(")
        node_at = src.find("function updateRowNode(")
        preview_at = src.find("function previewUrl(")
        self.assertTrue(0 < helper_at < rows_at < node_at < preview_at)
        helper = src[helper_at:rows_at]
        updater = src[node_at:preview_at]
        self.assertIn("function buildUrl(host,protocol,port)", helper)
        self.assertIn("WEB_RULES.httpsPorts.includes(port)", helper)
        self.assertIn("WEB_RULES.defaultPorts[protocol]===port", helper)
        self.assertIn("hasPort", helper)
        self.assertNotIn("buildRowsHtml(", updater)
        self.assertEqual(src.count("buildUrl(val,row.protocol,row.port)"), 3)
        self.assertIn("else values=src.map(previewUrl)", src)
        self.assertIn("if(/^https?:\\/\\//i.test(host))return host;", helper)
        self.assertNotIn('host.indexOf("http")===0', src)
        self.assertNotIn('String(val).indexOf("http")!==0', src)
        self.assertIn("if(/^https?:\\/\\//i.test(candidate))linkUrl=candidate", src)
        self.assertNotIn('"http://"+val', src)
        self.assertNotIn('String(row.port)==="443"?"https":"http"', src)
        self.assertNotIn("8443", src)
        self.assertNotIn("4443", src)

    def test_web_ui_bugfix_markers(self):
        src = fofatoto.WEB_HTML_TEMPLATE
        self.assertIn(r"/^[\w./:@%+\p{L}\p{N}\p{M}-]+/u", src)
        self.assertIn("function isResultsTableVisible()", src)
        self.assertIn("if(!isResultsTableVisible()){colWidthsRef=null;return}", src)
        self.assertIn('if(mode==="instant"&&preview.view.length)previewTable.resize();', src)
        self.assertIn("function hasTopLevelOr(query)", src)
        self.assertIn('(hasTopLevelOr(cur)?"("+cur+")":cur)+" && "+frag', src)
        self.assertIn("var iconExtractRequestId=0,iconExtractPending=false;", src)
        self.assertIn("if(requestId!==iconExtractRequestId)return;", src)
        self.assertIn("accounts.map(function(account){return [account.id,account.scope]})", src)
        self.assertIn("pending.scope!==currentScope", src)
        sort_at = src.index("function sortBy(col){")
        self.assertIn("exitPickMode();", src[sort_at:sort_at + 80])
        rem_at = src.index("function removeExclusion(index){")
        self.assertIn("exitPickMode();", src[rem_at:rem_at + 80])

    def test_table_hover_and_toolbar_overflow_tooltips(self):
        html = fofatoto.render_web_html()
        # 表格行悬停高亮仅作用在 tbody 数据行，跳过虚拟滚动占位行
        self.assertIn("tbody tr.vs-stripe{background:var(--table-stripe)}", html)
        self.assertIn("tbody tr:not(.vs-spacer):hover{background:#e8f0fe}", html)
        self.assertIn("#resultsTable.scrolling tbody tr:hover{background:transparent}", html)
        self.assertIn("#resultsTable.scrolling tbody tr.vs-stripe:hover{background:var(--table-stripe)}", html)
        self.assertIn('tr.className="vs-spacer"', html)
        self.assertIn('tr.style.display=count>0?"":"none"', html)
        self.assertIn("setSpacer(topSpacer,start,cols.length)", html)
        self.assertIn("setSpacer(bottomSpacer,total-end,cols.length)", html)
        self.assertIn("vh=Math.max(box.clientHeight||0,parseFloat(box.style.maxHeight)||0)", html)
        self.assertIn("tbody tr.vs-last td{border-bottom:none}", html)
        self.assertNotIn("max-height:calc(100dvh - 340px);min-height:160px", html)
        self.assertIn(".mini-btn{display:inline-flex;align-items:center;justify-content:center;height:26px;padding:0 8px;font-family:inherit;font-size:11px;line-height:16px;white-space:nowrap}", html)
        self.assertIn(".mini-btn[hidden]{display:none}", html)
        # 工具栏右侧状态文字截断并在悬停时提供全文 title
        self.assertIn(".cache-note{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}", html)
        self.assertIn(".cache-status{display:inline-flex;align-items:center;gap:8px;min-width:0;max-width:100%;flex:1 1 180px}", html)
        self.assertIn("if(msg)el.title=msg;else el.removeAttribute(\"title\")", html)
        self.assertIn("if(tip)el.title=tip;else el.removeAttribute(\"title\")", html)
        self.assertIn(".preview-status{font-size:11px;font-weight:600;color:var(--success);white-space:nowrap;max-width:260px;overflow:hidden;text-overflow:ellipsis}", html)

    def test_stats_bar_source_filter_wiring(self):
        html = fofatoto.render_web_html()
        for marker in (
            "function matchesSourceFilter(row,filter)",
            "function toggleSourceFilter(filter)",
            "function hasActiveFilters()",
            "function activeFilterStatusText(visibleCount)",
            'class="stat-item stat-filter',
            'data-source-filter="',
            'aria-pressed="',
            'onclick="toggleSourceFilter(&quot;',
            '.stat-filter.active[data-source-filter="fofa"]',
            '.stat-filter.active[data-source-filter="hunter"]',
            '.stat-filter.active[data-source-filter="both"]',
            'if(preview.sourceFilter&&!matchesSourceFilter(row,preview.sourceFilter))return false;',
            'reportedIps=hasActiveFilters()?null:data.unique_ips',
            'overlap>0||preview.sourceFilter==="both"',
        ):
            self.assertIn(marker, html)
        self.assertIn("excluded:[],sourceFilter:null", html)

    def test_table_cell_copy_wiring(self):
        html = fofatoto.render_web_html()
        for marker in (
            "td.cell-copied{background:#dcfce7;box-shadow:inset 0 0 0 1px #86efac}",
            "function fallbackCopyText(text)",
            "function copyTextToClipboard(text)",
            "function cellCopyText(td)",
            "function flashCopiedCell(td)",
            "function copyTableCell(td)",
            "function setupTableCopy()",
            'tbody.addEventListener("dblclick"',
            'tbody.addEventListener("contextmenu"',
            "if(pickModeActive||e.shiftKey)return;",
            "setupTableCopy();",
        ):
            self.assertIn(marker, html)



class ConfigFileOptionTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name)

    def test_default_config_stays_next_to_application(self):
        with mock.patch.object(fofatoto, "_app_config_dir", return_value=self.folder):
            cm = fofatoto.ConfigManager()
        self.assertEqual(cm.config_file, self.folder / "config.toml")
        self.assertEqual(cm.config_dir, self.folder)

    def test_default_prefers_toml_and_keeps_the_initial_path_on_reload(self):
        legacy = self.folder / "config.json"
        legacy.write_text('{"url":"https://fofa.info","key":"legacy-test-key"}', encoding="utf-8")
        with mock.patch.object(fofatoto, "_app_config_dir", return_value=self.folder):
            using_legacy = fofatoto.ConfigManager()
            self.assertEqual(using_legacy.get_client().key, "legacy-test-key")
            toml = self.folder / "config.toml"
            toml.write_text(fofatoto.DEFAULT_CONFIG_TOML.replace("your-fofa-key-here", "new-test-key"), encoding="utf-8")
            using_toml = fofatoto.ConfigManager()
        self.assertEqual(using_legacy.config_file, legacy)
        self.assertEqual(using_legacy.get_client().key, "legacy-test-key")
        self.assertEqual(using_toml.config_file, toml)
        self.assertEqual(using_toml.get_client().key, "new-test-key")
        self.assertEqual(fofatoto.ConfigManager(legacy).get_client().key, "legacy-test-key")

    def test_broken_preferred_toml_has_no_fallback_to_legacy(self):
        toml = self.folder / "config.toml"
        toml.write_text('[[accounts]]\nkey = "broken-test-key" !', encoding="utf-8")
        (self.folder / "config.json").write_text(
            '{"url":"https://fofa.info","key":"legacy-test-key"}', encoding="utf-8"
        )
        with (
            mock.patch.object(fofatoto, "_app_config_dir", return_value=self.folder),
            mock.patch.object(sys, "stderr", io.StringIO()) as stderr,
        ):
            cm = fofatoto.ConfigManager()
            self.assertIsNone(cm.get_client())
            errors = cm.public_status()["config_issues"]
        self.assertIn(str(toml), errors[0])
        self.assertIn("第 2 行、第 25 列", errors[0])
        self.assertNotIn("broken-test-key", stderr.getvalue() + errors[0])

    def test_profile_is_official_only_by_configured_host(self):
        path = self.folder / "account.json"
        for url, official in (
            ("https://fofa.info", True),
            ("https://en.fofa.info/", True),
            ("https://fofa.info:443/", True),
            ("https://fafaapi.info", False),
            ("https://relay.example", False),
            ("https://fofa.info.relay.example", False),
            ("https://fofa.info@relay.example", False),
        ):
            with self.subTest(url=url):
                path.write_text(json.dumps({"url": url, "key": "test-key"}), encoding="utf-8")
                self.assertEqual(fofatoto.ConfigManager(path).public_status()["official"], official)

    def test_selected_config_loads_and_hot_reloads(self):
        path = self.folder / "official.json"
        payload = {
            "url": "https://fofa.info", "key": "first-test-key",
            "web_auth": {"enabled": True, "secret": "old-secret"},
        }
        path.write_text(json.dumps(payload), encoding="utf-8")
        cm = fofatoto.ConfigManager(path)
        self.assertEqual(cm.get_client().key, "first-test-key")
        self.assertEqual(cm.public_status()["config_path"], str(path.resolve()))

        payload["key"] = "second-longer-test-key"
        payload["web_auth"]["secret"] = "new-secret-longer"
        path.write_text(json.dumps(payload), encoding="utf-8")
        self.assertEqual(cm.get_client().key, "second-longer-test-key")
        self.assertEqual(cm.web_auth_secret, "new-secret-longer")

    def test_legacy_config_uses_default_account_and_preserves_the_file(self):
        path = self.folder / "legacy.json"
        config = {
            "url": "https://fofa.info/",
            "key": "legacy-test-key",
            "web_auth": {"enabled": True, "secret": "legacy-test-secret"},
            "extra": {"setting": 1},
        }
        path.write_text(json.dumps(config), encoding="utf-8")
        path.chmod(stat.S_IREAD)
        self.addCleanup(path.chmod, stat.S_IREAD | stat.S_IWRITE)
        original = path.read_bytes()
        original_stat = path.stat()
        cm = fofatoto.ConfigManager(path)
        self.assertTrue(cm.ensure_exists())
        self.assertEqual(cm.get_client().key, "legacy-test-key")
        self.assertEqual(cm.web_auth_secret, "legacy-test-secret")
        self.assertEqual(cm.public_status()["account_name"], "FOFA 官方")
        self.assertTrue(cm.public_status()["account_use_profile_name"])
        self.assertEqual(path.read_bytes(), original)
        self.assertTrue(os.path.samestat(original_stat, path.stat()))
        self.assertEqual(path.stat().st_mtime_ns, original_stat.st_mtime_ns)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), stat.S_IMODE(original_stat.st_mode))
        with mock.patch.object(Path, "read_text") as read_text:
            cm.load()
        read_text.assert_not_called()
        self.assertEqual(list(self.folder.iterdir()), [path])

    def test_read_only_flat_config_is_usable_without_attempting_a_write(self):
        path = self.folder / "read-only.json"
        original = '{"url":"https://fofa.info","key":"read-only-test-key"}'
        path.write_text(original, encoding="utf-8")
        cm = fofatoto.ConfigManager(path)
        with (
            mock.patch.object(fofatoto.os, "replace", side_effect=AssertionError("unexpected replace")) as replace,
            mock.patch.object(Path, "write_text", side_effect=AssertionError("unexpected write")) as write,
        ):
            self.assertEqual(cm.get_client().key, "read-only-test-key")
            self.assertTrue(cm.public_status()["configured"])
        replace.assert_not_called()
        write.assert_not_called()
        self.assertEqual(path.read_text(encoding="utf-8"), original)
        self.assertEqual(list(self.folder.iterdir()), [path])

    def test_legacy_json_with_custom_suffix_or_no_suffix(self):
        for filename in ("credentials", "credentials.cfg"):
            with self.subTest(filename=filename):
                path = self.folder / filename
                path.write_text(
                    '{"url":"https://relay.example/prefix","key":"legacy-test-key"}', encoding="utf-8-sig"
                )
                cm = fofatoto.ConfigManager(path)
                self.assertEqual(cm.get_client().key, "legacy-test-key")
                self.assertEqual(cm.public_status()["account_name"], "relay.example")
                self.assertEqual(cm.public_status()["config_format"], "JSON")

    def test_draft_json_accounts_direct_users_to_toml(self):
        path = self.folder / "draft.json"
        entry = {"url": "https://fofa.info", "key": "draft-test-key"}
        for accounts in ([{"id": "work", **entry}], {"work": entry}):
            with self.subTest(accounts=type(accounts)):
                original = json.dumps({"accounts": accounts})
                path.write_text(original, encoding="utf-8")
                cm = fofatoto.ConfigManager(path)
                self.assertIsNone(cm.get_client())
                issue = cm.public_status()["config_issues"][0]
                self.assertIn("config.toml", issue)
                self.assertNotIn(entry["key"], issue)
                self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_relative_config_uses_current_working_directory(self):
        original_cwd = Path.cwd()
        try:
            os.chdir(self.folder)
            cm = fofatoto.ConfigManager(Path("accounts") / "official.json")
        finally:
            os.chdir(original_cwd)
        self.assertEqual(cm.config_file, self.folder / "accounts" / "official.json")

    def test_missing_selected_config_creates_the_matching_template(self):
        for suffix, parser in ((".TOML", tomllib.loads), (".json", json.loads)):
            with self.subTest(suffix=suffix), mock.patch.object(sys, "stdout", io.StringIO()):
                path = self.folder / f"new-account{suffix}"
                cm = fofatoto.ConfigManager(path)
                self.assertFalse(cm.ensure_exists())
                self.assertEqual(parser(path.read_text(encoding="utf-8")), parser(cm.config_template))
                if os.name == "posix":
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0)
                self.assertIsNone(cm.get_client())
        self.assertFalse((self.folder / "config.toml").exists())

    def test_first_run_toml_only_needs_the_key(self):
        with (
            mock.patch.object(fofatoto, "_app_config_dir", return_value=self.folder),
            mock.patch.object(sys, "argv", ["fofatoto.py", "-c"]),
            mock.patch.object(fofatoto, "announce_update"),
            mock.patch.object(sys, "stdout", io.StringIO()) as stdout,
            mock.patch.object(sys, "stderr", io.StringIO()) as stderr,
            mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse({"username": "alice"})) as upstream,
        ):
            with self.assertRaises(SystemExit) as error:
                fofatoto.main()
            self.assertEqual(error.exception.code, 1)
            path = self.folder / "config.toml"
            template = path.read_text(encoding="utf-8")
            self.assertEqual(tomllib.loads(template), {
                "accounts": [{"url": "https://fofa.info", "key": "your-fofa-key-here"}],
                "web_auth": {"enabled": False, "secret": ""},
            })
            self.assertIn('# name = "个人账号"', template)
            self.assertIn('# default_account = "个人账号"', template)
            self.assertIn(str(path), stdout.getvalue())
            self.assertIn(template, stderr.getvalue())
            upstream.assert_not_called()
            path.write_text(template.replace("your-fofa-key-here", "first-run-test-key"), encoding="utf-8")
            fofatoto.main()
        upstream.assert_called_once()
        self.assertIn("FOFA 账号: FOFA 官方", stdout.getvalue())

    def test_unnamed_single_account_uses_a_service_label(self):
        path = self.folder / "accounts.toml"
        for url, name in (
            ("https://en.fofa.info", "FOFA 官方"),
            ("https://relay.example:8080/fofa", "relay.example"),
        ):
            with self.subTest(url=url):
                path.write_text(f'[[accounts]]\nurl = "{url}"\nkey = "unnamed-test-key"\n', encoding="utf-8")
                cm = fofatoto.ConfigManager(path)
                self.assertEqual(cm.get_client().account_name, name)
                status = cm.public_status()
                self.assertEqual(status["service_url"], url)
                self.assertTrue(status["account_use_profile_name"])

    def test_example_toml_has_multiple_accounts_and_optional_auth(self):
        text = Path(__file__).with_name("config.example.toml").read_text(encoding="utf-8")
        config = tomllib.loads(text)
        names = [account["name"].strip() for account in config["accounts"]]
        self.assertEqual(len(names), 2)
        self.assertEqual(len(set(names)), 2)
        self.assertTrue(all(names))
        self.assertIn(config["default_account"].strip(), names)
        self.assertTrue(all(set(account) == {"name", "url", "key"} for account in config["accounts"]))
        self.assertNotIn("web_auth", config)
        self.assertIn("# [web_auth]\n# enabled = true", text)

    def test_legacy_example_still_uses_the_released_schema(self):
        text = Path(__file__).with_name("config.example.json").read_text(encoding="utf-8")
        self.assertEqual(json.loads(text), json.loads(fofatoto.LEGACY_CONFIG_JSON))

    def test_account_config_issues_locate_fields_and_keep_the_valid_default(self):
        path = self.folder / "accounts.toml"
        valid = 'url = "https://relay.example/api"\nkey = "private-test-key"\n'
        path.write_text(
            'default_account = "重名"\n'
            '[[accounts]]\nname = "坏地址"\nurl = "relay.example"\nkey = "key-one"\n'
            '[[accounts]]\nname = "坏端口"\nurl = "https://relay.example:70000"\nkey = "key-two"\n'
            '[[accounts]]\nname = "占位"\nurl = "https://fofa.info"\nkey = "your-api-key"\n'
            '[[accounts]]\nname = "停用"\nenabled = false\n' + valid +
            '[[accounts]]\nname = 42\n' + valid +
            '[[accounts]]\nname = "重名"\n' + valid +
            '[[accounts]]\nname = " 重名 "\n' + valid +
            '[[accounts]]\nname = " 团队 "\n' + valid +
            '[web_auth]\nenabled = true\nsecret = "private-web-test-secret"\n',
            encoding="utf-8-sig",
        )
        manager = fofatoto.ConfigManager(path)
        status = manager.public_status()
        self.assertEqual(status["account_name"], "团队")
        self.assertEqual([entry["name"] for entry in status["accounts"]], ["团队"])
        self.assertEqual(manager.get_client(" 团队 ").base_url, "https://relay.example/api")
        self.assertIsNone(manager.get_client("重名"))
        self.assertIsNone(manager.get_client("停用"))
        self.assertTrue(status["web_auth_enabled"])
        issues = status["config_issues"]
        for field, issue in zip(("accounts[0].url", "accounts[1].url", "accounts[2].key",
                                 "accounts[3].enabled", "accounts[4].name", "accounts[5].name",
                                 "accounts[6].name",
                                 "default_account"), issues, strict=True):
            self.assertTrue(issue.startswith(field), issue)
        self.assertIn("注释整个 [[accounts]] 段", issues[3])
        self.assertIn("已使用「团队」", issues[-1])
        self.assertNotIn("private-test-key", json.dumps(status))
        self.assertNotIn("private-web-test-secret", json.dumps(status))

    def test_hunter_placeholder_key_and_invalid_provider_rejected(self):
        path = self.folder / "hunter_placeholder.toml"
        path.write_text(
            '[[accounts]]\nname = "Hunter"\nprovider = "hunter"\nkey = "your-hunter-key-here"\n'
            '[[accounts]]\nname = "Unknown"\nprovider = "shodan"\nkey = "private-unknown-key"\n',
            encoding="utf-8",
        )
        manager = fofatoto.ConfigManager(path)
        status = manager.public_status()
        self.assertFalse(status["configured"])
        self.assertIsNone(manager.get_client())
        self.assertTrue(any("Hunter API Key" in issue for issue in status["config_issues"]))
        self.assertTrue(any('accounts[1].provider 需要填写 "fofa" 或 "hunter"' == issue for issue in status["config_issues"]))
        self.assertNotIn("private-unknown-key", json.dumps(status))

    def test_json_diagnostics_keep_last_working_account_and_clear_after_edit(self):
        path = self.folder / "accounts.json"
        valid = json.dumps({"url": "https://example.test", "key": "sample-key"})
        path.write_text(valid, encoding="utf-8")
        manager = fofatoto.ConfigManager(path)
        self.assertEqual(manager.public_status()["config_issues"], [])
        path.write_text('{\n"accounts": [}', encoding="utf-8")
        with mock.patch.object(sys, "stderr", io.StringIO()):
            status = manager.public_status()
        self.assertEqual(status["account_name"], "example.test")
        self.assertIn("第 2 行", status["config_issues"][0])
        self.assertIn("列", status["config_issues"][0])
        self.assertIn("沿用上一次成功读取的配置", status["config_issues"][0])
        path.write_text(valid.replace("example.test", "second.test"), encoding="utf-8")
        self.assertEqual(manager.public_status()["account_name"], "second.test")
        self.assertEqual(manager.config_issues, [])

    def test_toml_unclosed_value_reports_eof_and_keeps_last_snapshot(self):
        path = self.folder / "accounts.toml"
        valid = (
            '[[accounts]]\nname = "个人账号"\n'
            'url = "https://fofa.info"\nkey = "loaded-test-key"\n'
        )
        path.write_text(valid, encoding="utf-8")
        manager = fofatoto.ConfigManager(path)
        self.assertEqual(manager.get_client().key, "loaded-test-key")
        path.write_text(valid + '[web_auth]\nsecret = "unclosed-test-secret', encoding="utf-8")
        with mock.patch.object(sys, "stderr", io.StringIO()) as stderr:
            status = manager.public_status()
            self.assertEqual(manager.get_client().key, "loaded-test-key")
        issue = status["config_issues"][0]
        self.assertIn("第 6 行、第 31 列", issue)
        self.assertIn(str(path), issue)
        self.assertIn("沿用上一次成功读取的配置", issue)
        self.assertNotIn("unclosed-test-secret", issue + stderr.getvalue())
        self.assertEqual(stderr.getvalue().count("[警告]"), 1)
        path.write_text(valid.replace("个人账号", "日常工作"), encoding="utf-8")
        self.assertIsNone(manager.get_client("个人账号"))
        self.assertEqual(manager.public_status()["account_name"], "日常工作")
        self.assertEqual(manager.config_issues, [])

    def test_main_uses_selected_config_in_web_check_and_query_modes(self):
        path = self.folder / "official.json"
        path.write_text(
            json.dumps({"url": "https://fofa.info", "key": "selected-test-key"}),
            encoding="utf-8",
        )
        for mode in (["-w"], ["-c"], ['domain="example.com"']):
            with (
                self.subTest(mode=mode),
                mock.patch.object(sys, "argv", ["fofatoto.py", "--config", str(path), *mode]),
                mock.patch.object(sys, "stdout", io.StringIO()),
                mock.patch.object(fofatoto, "announce_update"),
                mock.patch.object(fofatoto, "print_account_status") as account,
                mock.patch.object(fofatoto, "handle_single_mode") as single,
                mock.patch.object(fofatoto, "FofaWebServer") as server,
            ):
                fofatoto.main()
                if mode == ["-w"]:
                    manager = server.call_args.args[0]
                    self.assertEqual(manager.config_file, path.resolve())
                    self.assertEqual(manager.get_client().key, "selected-test-key")
                    server.return_value.start.assert_called_once()
                    account.assert_not_called()
                else:
                    self.assertEqual(account.call_args.args[0].key, "selected-test-key")
                    server.assert_not_called()
                    self.assertEqual(single.call_count, int(mode != ["-c"]))


class AggregateRecordsTest(unittest.TestCase):
    def test_hunter_virtual_hosts_sharing_an_ip_keep_their_own_endpoints(self):
        endpoint = {"ip": "192.0.2.9", "port": 8443, "protocol": "https", "base_protocol": "tcp"}
        hunter = [
            dict(endpoint, url="https://192.0.2.9/docs?q=1", domain=site)
            for site in ("alpha.example.test", "BETA.example.test.")
        ]
        rows = fofatoto._merge_aggregate_records(
            {"fofa": [dict(endpoint, host="alpha.example.test")], "hunter": hunter}, ["source", "url"],
        )
        self.assertEqual(
            [(row["source"], row["url"]) for row in rows],
            [("FOFA / Hunter", "https://alpha.example.test:8443"),
             ("Hunter", "https://beta.example.test:8443/docs?q=1")],
        )

    def test_equivalent_origins_normalize_and_preserve_both_sources(self):
        fofa = {
            "host": "HTTPS://Example.Test.:443", "ip": "192.0.2.9", "port": "443",
            "protocol": "HTTPS", "base_protocol": "TCP", "title": "",
        }
        hunter = {
            "url": "https://example.test/path", "ip": "192.0.2.9", "port": 443,
            "protocol": "https", "base_protocol": "tcp", "web_title": "演示站点",
        }
        v6_fofa = dict(fofa, host="[2001:0db8::1]:443", ip="2001:0db8::1", title="IPv6")
        v6_hunter = dict(hunter, url="https://[2001:db8::1]", ip="2001:db8::1")
        rows = fofatoto._merge_aggregate_records(
            {"fofa": [fofa, v6_fofa], "hunter": [hunter, hunter, v6_hunter]},
            ["source", "url", "ip", "port", "title"],
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual([row["source"] for row in rows], ["FOFA / Hunter", "FOFA / Hunter"])
        self.assertEqual([row["title"] for row in rows], ["演示站点", "IPv6"])
        self.assertEqual((rows[1]["ip"], rows[1]["url"]), ("2001:db8::1", "https://[2001:db8::1]"))

    def test_distinct_or_uncertain_endpoint_identities_stay_separate(self):
        fofa = {
            "host": "example.test", "ip": "192.0.2.9", "port": "443",
            "protocol": "https", "base_protocol": "tcp",
        }
        hunter = {
            "url": "https://example.test", "ip": "192.0.2.9", "port": 443,
            "protocol": "https", "base_protocol": "tcp",
        }
        cases = (
            {"url": "https://other.example.test"},
            {"ip": "192.0.2.10"},
            {"port": 8443, "url": "https://example.test:8443"},
            {"protocol": "http", "url": "http://example.test:443"},
            {"base_protocol": "udp"},
            {"ip": ""},
            {"url": "https://example.test:8443"},
            {"url": "https://[invalid"},
            {"domain": "other.example.test"},
            {"domain": "example.test/path"},
        )
        for alternate in cases:
            with self.subTest(alternate=alternate):
                rows = fofatoto._merge_aggregate_records(
                    {"fofa": [fofa], "hunter": [dict(hunter, **alternate)]}, ["source"],
                )
                self.assertEqual([row["source"] for row in rows], ["FOFA", "Hunter"])
        without_transport = {"fofa": [dict(fofa, base_protocol="")], "hunter": [dict(hunter, base_protocol="")]}
        rows = fofatoto._merge_aggregate_records(without_transport, ["source"])
        self.assertEqual([row["source"] for row in rows], ["FOFA", "Hunter"])
        for incomplete in ({"url": "", "domain": ""}, {"url": "example.test", "port": ""}, {"url": "https://example.test:0", "port": ""}):
            with self.subTest(incomplete=incomplete):
                record = dict(hunter, **incomplete)
                rows = fofatoto._merge_aggregate_records({"hunter": [record, record]}, ["source", "port"])
                self.assertEqual(len(rows), 2)
                if incomplete.get("port") == "":
                    self.assertIsNone(rows[0]["port"])
        padded = dict(fofa, port=" 443 ")
        merged = fofatoto._merge_aggregate_records({"fofa": [padded], "hunter": [hunter]}, ["source", "port"])
        self.assertEqual([(row["source"], row["port"]) for row in merged], [("FOFA / Hunter", 443)])

    def test_extended_aggregate_fields_merge_and_clean_domain_placeholder(self):
        fofa = {
            "host": "https://app.example.test", "ip": "192.0.2.9", "port": "443",
            "protocol": "https", "base_protocol": "tcp",
            "domain": "example.test", "os": "Linux", "org": "", "icp": "-", "region": "",
            "header": "",
        }
        hunter = {
            "url": "https://app.example.test", "ip": "192.0.2.9", "port": 443,
            "protocol": "https", "base_protocol": "tcp",
            "domain": "-", "os": "Ubuntu", "as_org": "Example ISP",
            "number": "京ICP备030173号", "company": "示例科技有限公司", "province": "北京市",
            "status_code": 200, "component": [{"name": "nginx", "version": "1.24.0"}],
            "header": "HTTP/1.1 200 OK", "banner": "TLS",
        }
        fofa_only = {
            "host": "https://sub.example.test", "ip": "192.0.2.10", "port": "443",
            "protocol": "https", "base_protocol": "tcp",
            "domain": "example.test", "header": "HTTP/1.1 302 Found\r\nServer: nginx\r\n",
            "icp": "京ICP证030173号",
        }
        hunter_ip_only = {
            "url": "https://192.0.2.11:8443", "ip": "192.0.2.11", "port": 8443,
            "protocol": "https", "base_protocol": "tcp",
            "domain": "-", "company": "—", "number": "-", "status_code": 0,
        }
        cols = ["source", "domain", "status_code", "company", "component", "os", "org", "icp", "region", "header", "banner"]
        fofa_fields = fofatoto._aggregate_provider_fields("fofa", cols).split(",")
        hunter_fields = fofatoto._aggregate_provider_fields("hunter", cols).split(",")
        self.assertIn("header", fofa_fields)
        for hunter_only in ("status_code", "company", "component"):
            self.assertNotIn(hunter_only, fofa_fields)
            self.assertIn(hunter_only, hunter_fields)
        rows = fofatoto._merge_aggregate_records(
            {"fofa": [fofa, fofa_only], "hunter": [hunter, hunter_ip_only]}, cols,
        )
        self.assertEqual(len(rows), 3)
        merged, fofa_row, ip_row = rows
        self.assertEqual(merged["source"], "FOFA / Hunter")
        self.assertEqual(merged["domain"], "app.example.test")
        self.assertEqual(merged["status_code"], 200)
        self.assertEqual(merged["company"], "示例科技有限公司")
        self.assertEqual(merged["component"], [{"name": "nginx", "version": "1.24.0"}])
        self.assertEqual(merged["os"], "Linux")
        self.assertEqual(merged["org"], "Example ISP")
        self.assertEqual(merged["icp"], "京ICP备030173号")
        self.assertEqual(merged["region"], "北京")
        self.assertEqual(merged["header"], "HTTP/1.1 200 OK")
        self.assertEqual(merged["banner"], "TLS")

        self.assertEqual(fofa_row["source"], "FOFA")
        self.assertEqual(fofa_row["domain"], "sub.example.test")
        self.assertEqual(fofa_row["status_code"], 302)
        self.assertEqual(fofa_row["icp"], "京ICP证030173号")

        self.assertEqual(ip_row["source"], "Hunter")
        self.assertEqual(ip_row["domain"], "")
        self.assertEqual(ip_row["company"], "")
        self.assertEqual(ip_row["icp"], "")
        self.assertIsNone(ip_row["status_code"])

    def test_aggregate_normalizes_geo_fields_and_default_columns(self):
        self.assertEqual(
            fofatoto.HUNTER_DEFAULT_FIELD_LIST,
            ["ip", "domain", "url", "port", "protocol", "web_title", "status_code", "number", "country"],
        )
        self.assertEqual(
            fofatoto.AGGREGATE_DEFAULT_FIELD_LIST,
            ["ip", "domain", "url", "port", "protocol", "title", "status_code", "icp", "country"],
        )
        self.assertEqual(fofatoto._COUNTRY_ZH_TO_CODE["中国"], "CN")
        self.assertEqual(fofatoto._COUNTRY_ZH_TO_CODE["中国香港"], "HK")
        self.assertEqual(fofatoto._COUNTRY_ZH_TO_CODE["美国"], "US")
        self.assertNotIn("UK", fofatoto._COUNTRY_ZH_TO_CODE.values())

        fofa_rows = [
            {
                "host": "https://a.example.test", "ip": "192.0.2.1", "port": "443",
                "protocol": "https", "base_protocol": "tcp",
                "country": "CN", "region": "Guangdong", "city": "Dongguan",
                "header": "HTTP/2 200\r\ncontent-type: text/html",
            },
            {
                "host": "https://hk.example.test", "ip": "192.0.2.2", "port": "443",
                "protocol": "https", "base_protocol": "tcp",
                "country": "HK", "region": "Hong Kong", "city": "Hong Kong",
            },
            {
                "host": "https://sg.example.test", "ip": "192.0.2.3", "port": "443",
                "protocol": "https", "base_protocol": "tcp",
                "country": "SG", "region": "Singapore", "city": "Singapore",
            },
            {
                "host": "https://us.example.test", "ip": "192.0.2.4", "port": "443",
                "protocol": "https", "base_protocol": "tcp",
                "country": "US", "region": "California", "city": "San Jose",
            },
        ]
        hunter_rows = [
            {
                "url": "https://b.example.test", "ip": "192.0.2.5", "port": 443,
                "protocol": "https", "base_protocol": "tcp",
                "country": "中国", "province": "广东省", "city": "东莞市",
            },
            {
                "url": "https://c.example.test", "ip": "192.0.2.6", "port": 443,
                "protocol": "https", "base_protocol": "tcp",
                "country": "中国", "province": "江苏省", "city": "南京市",
            },
            {
                "url": "https://d.example.test", "ip": "192.0.2.7", "port": 443,
                "protocol": "https", "base_protocol": "tcp",
                "country": "中国", "province": "中国香港", "city": "中国香港",
            },
            {
                "url": "https://e.example.test", "ip": "192.0.2.8", "port": 443,
                "protocol": "https", "base_protocol": "tcp",
                "country": "中国", "province": "未知", "city": "中国",
            },
        ]
        rows = fofatoto._merge_aggregate_records(
            {"fofa": fofa_rows, "hunter": hunter_rows},
            ["source", "status_code", "country", "region", "city"],
        )
        self.assertEqual(rows[0]["status_code"], 200)
        self.assertEqual(
            [(r["country"], r["region"], r["city"]) for r in rows],
            [
                ("中国", "广东", "东莞"),
                ("中国香港", "香港", "香港"),
                ("新加坡", "Singapore", "新加坡"),
                ("美国", "California", "圣何塞"),
                ("中国", "广东", "东莞"),
                ("中国", "江苏", "南京"),
                ("中国香港", "香港", "香港"),
                ("中国", "", ""),
            ],
        )

    def test_aggregate_header_multi_status_server_fallback_cert_and_cleanup(self):
        fofa = {
            "host": "https://Sub.Example.Test.", "ip": "192.0.2.15", "port": "443",
            "protocol": "https", "base_protocol": "tcp",
            "domain": "example.test", "title": "  \n\t ",
            "header": "HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK\r\nServer: openresty/1.25\r\n",
            "server": "-", "os": "unknown", "org": "无", "icp": "未知",
            "cert": "CN=sub.example.test", "lastupdatetime": "2026-12-07 10:00:00",
        }
        hunter = {
            "url": "https://sub.example.test", "ip": "192.0.2.15", "port": 443,
            "protocol": "https", "base_protocol": "tcp",
            "domain": "SUB.EXAMPLE.TEST.", "web_title": "\n  演示\t站点 \r\n",
            "header_server": "nginx", "os": "Linux", "as_org": "Example ASN",
            "number": "京ICP备030173号", "ssl_certificate": "Hunter Cert",
            "status_code": 200, "updated_at": "2026-12-07T10:20:30+08:00",
        }
        fofa_ws = {
            "host": "http://ws.example.test", "ip": "192.0.2.16", "port": "80",
            "protocol": "http", "base_protocol": "tcp",
            "header": "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n",
        }
        hunter_iso = {
            "url": "https://iso.example.test", "ip": "192.0.2.17", "port": 443,
            "protocol": "https", "base_protocol": "tcp",
            "domain": "ISO.Example.Test.", "updated_at": "2026-12-07T08:09:10Z",
        }
        cols = ["source", "domain", "title", "status_code", "server", "os", "org", "icp", "cert", "updated_at"]
        rows = fofatoto._merge_aggregate_records(
            {"fofa": [fofa, fofa_ws], "hunter": [hunter, hunter_iso]}, cols,
        )
        self.assertEqual(len(rows), 3)
        merged, ws_row, iso_row = rows
        self.assertEqual(merged["source"], "FOFA / Hunter")
        self.assertEqual(merged["domain"], "sub.example.test")
        self.assertEqual(merged["title"], "演示 站点")
        self.assertEqual(merged["status_code"], 200)
        self.assertEqual(merged["server"], "openresty/1.25")
        self.assertEqual(merged["os"], "Linux")
        self.assertEqual(merged["org"], "Example ASN")
        self.assertEqual(merged["icp"], "京ICP备030173号")
        self.assertEqual(merged["cert"], "CN=sub.example.test")
        self.assertEqual(merged["updated_at"], "2026-12-07 10:00:00")
        self.assertEqual(ws_row["status_code"], 101)
        self.assertEqual(iso_row["domain"], "iso.example.test")
        self.assertEqual(iso_row["updated_at"], "2026-12-07 08:09:10")

    def test_aggregate_auxiliary_fields_placeholders_and_redos_guard(self):
        # 1. _aggregate_provider_fields 附带辅助字段，确保默认聚合港澳台对齐、city==country 清洗和 FOFA Server 回退生效
        hunter_country = fofatoto._aggregate_provider_fields("hunter", ["source", "country"]).split(",")
        self.assertIn("province", hunter_country)
        self.assertIn("city", hunter_country)
        hunter_city = fofatoto._aggregate_provider_fields("hunter", ["source", "city"]).split(",")
        self.assertIn("country", hunter_city)
        fofa_server = fofatoto._aggregate_provider_fields("fofa", ["source", "server"]).split(",")
        self.assertIn("header", fofa_server)

        rows_country = fofatoto._merge_aggregate_records(
            {"hunter": [{"url": "https://hk.test", "ip": "192.0.2.21", "port": 443, "protocol": "https", "base_protocol": "tcp", "country": "中国", "province": "香港"}]},
            ["source", "country"],
        )
        self.assertEqual(rows_country[0]["country"], "中国香港")
        self.assertNotIn("region", rows_country[0])

        rows_city = fofatoto._merge_aggregate_records(
            {"hunter": [{"url": "https://cn.test", "ip": "192.0.2.22", "port": 443, "protocol": "https", "base_protocol": "tcp", "country": "中国", "city": "中国"}]},
            ["source", "city"],
        )
        self.assertEqual(rows_city[0]["city"], "")
        self.assertNotIn("country", rows_city[0])

        rows_server = fofatoto._merge_aggregate_records(
            {"fofa": [{"host": "https://srv.test", "ip": "192.0.2.23", "port": "443", "protocol": "https", "base_protocol": "tcp", "server": "-", "header": "HTTP/1.1 200 OK\r\nServer: Caddy\r\n"}]},
            ["source", "server"],
        )
        self.assertEqual(rows_server[0]["server"], "Caddy")
        self.assertNotIn("header", rows_server[0])

        # 2. Hunter domain 占位符（none/unknown/无）在端点提取前清洗，不改写 display_url 且能合并 FOFA
        for placeholder in ("none", "unknown", "无", "N/A"):
            with self.subTest(placeholder=placeholder):
                merged = fofatoto._merge_aggregate_records(
                    {
                        "fofa": [{"host": "https://192.0.2.30:8443", "ip": "192.0.2.30", "port": "8443", "protocol": "https", "base_protocol": "tcp"}],
                        "hunter": [{"url": "https://192.0.2.30:8443", "ip": "192.0.2.30", "port": 8443, "protocol": "https", "base_protocol": "tcp", "domain": placeholder}],
                    },
                    ["source", "url", "domain"],
                )
                self.assertEqual(len(merged), 1)
                self.assertEqual(merged[0]["source"], "FOFA / Hunter")
                self.assertEqual(merged[0]["url"], "https://192.0.2.30:8443")
                self.assertEqual(merged[0]["domain"], "")

        # 3. Ho Chi Minh City / 胡志明市 归一化与 ReDoS 线性时间保护
        self.assertEqual(fofatoto._normalize_aggregate_city("Ho Chi Minh City"), "胡志明市")
        self.assertEqual(fofatoto._normalize_aggregate_city("胡志明市"), "胡志明市")
        evil_spaces = "a" + " " * 50000 + "x"
        t0 = time.monotonic()
        self.assertEqual(fofatoto._normalize_aggregate_region(evil_spaces), evil_spaces)
        self.assertEqual(fofatoto._normalize_aggregate_city(evil_spaces), evil_spaces)
        self.assertLess(time.monotonic() - t0, 0.5)


class PreviewCacheContractTest(unittest.TestCase):
    WORK = '[[accounts]]\nname = "工作号"\nurl = "https://fofa.info"\nkey = "test-official-key"\n'
    RELAY = '[[accounts]]\nname = "团队 + 中转"\nurl = "https://relay.example/path"\nkey = "test-relay-key"\n'

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "config.toml"
        self.path.write_text(
            fofatoto.DEFAULT_CONFIG_TOML.replace("your-fofa-key-here", "cache-test-key"),
            encoding="utf-8",
        )
        self.manager = fofatoto.ConfigManager(self.path)

    def _handler(self):
        handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
        handler.config_manager = self.manager
        handler._send_json = mock.Mock()
        return handler

    def _write_config(self, content: str):
        before = self.path.stat() if self.path.exists() else None
        self.path.write_text(content, encoding="utf-8")
        if before is not None:
            after = self.path.stat()
            if after.st_mtime_ns <= before.st_mtime_ns:
                os.utime(self.path, ns=(after.st_atime_ns, before.st_mtime_ns + 1_000_000))

    def _write_accounts(self):
        config = 'default_account = "工作号"\n' + self.RELAY + self.WORK
        self._write_config(config)
        return config

    def test_config_revisions_identify_the_server_after_its_clock_restarts(self):
        self._write_accounts()
        with mock.patch.object(fofatoto.time, "monotonic_ns", return_value=10_000_000):
            first = self.manager.public_status()
            next_read = self.manager.public_status("团队 + 中转")
        self.assertTrue(first["config_instance"])
        self.assertEqual(first["config_instance"], next_read["config_instance"])
        self.assertGreater(next_read["config_revision"], first["config_revision"])

        with mock.patch.object(fofatoto.time, "monotonic_ns", return_value=1_000):
            restarted = fofatoto.ConfigManager(self.path).public_status()
        self.assertNotEqual(restarted["config_instance"], first["config_instance"])
        self.assertLess(restarted["config_revision"], first["config_revision"])

    def test_account_list_and_cache_scope_follow_the_requested_account(self):
        self._write_accounts()
        default = self.manager.public_status()
        self.assertEqual(default["account_name"], "工作号")
        self.assertEqual(self.manager.get_client().key, "test-official-key")
        handler = self._handler()
        handler.path = "/api/config?account=" + urllib.parse.quote("团队 + 中转")
        handler._web_auth_check = mock.Mock(return_value=False)
        handler.do_GET()
        selected = handler._send_json.call_args.args[0]["data"]
        self.assertEqual(selected["account_name"], "团队 + 中转")
        self.assertFalse(selected["account_use_profile_name"])
        self.assertEqual([entry["name"] for entry in selected["accounts"]], ["团队 + 中转", "工作号"])
        self.assertEqual(selected["service_url"], "https://relay.example/path")
        self.assertFalse(selected["official"])
        self.assertNotEqual(selected["cache_scope"], default["cache_scope"])
        self.assertNotIn("test-relay-key", json.dumps(selected))
        self.assertNotIn("test-official-key", json.dumps(selected))

    def test_commented_account_is_rejected_by_all_query_routes(self):
        config = self._write_accounts()
        self.assertIsNotNone(self.manager.get_client("团队 + 中转"))
        commented = "".join("# " + line for line in self.RELAY.splitlines(keepends=True))
        self.path.write_text(config.replace(self.RELAY, commented), encoding="utf-8")
        handler = self._handler()
        handler._web_auth_check = mock.Mock(return_value=False)
        handler._read_body = mock.Mock()
        for route in ("search", "export", "batch"):
            with self.subTest(route=route):
                handler.path = f"/api/{route}?account=" + urllib.parse.quote("团队 + 中转")
                handler.do_POST()
                data = handler._send_json.call_args.args[0]
                self.assertFalse(data["success"])
                self.assertTrue(data["data"]["account_missing"])
                self.assertEqual([entry["name"] for entry in data["data"]["accounts"]], ["工作号"])
        handler._read_body.assert_not_called()
        self.assertEqual(self.manager.get_client().key, "test-official-key")

    def test_commenting_out_all_accounts_drops_the_last_working_credentials(self):
        config = self._write_accounts()
        self.assertEqual(self.manager.get_client().key, "test-official-key")
        self.path.write_text(config.replace(self.WORK, ""), encoding="utf-8")
        self.assertEqual(self.manager.get_client().key, "test-relay-key")
        self.assertIsNone(self.manager.get_client("工作号"))
        self.path.write_text(
            "".join("# " + line for line in config.splitlines(keepends=True)), encoding="utf-8"
        )
        self.assertIsNone(self.manager.get_client())
        self.assertFalse(self.manager.is_valid())
        status = self.manager.public_status("工作号")
        self.assertTrue(status["account_missing"])
        self.assertFalse(status["configured"])
        self.assertEqual(status["accounts"], [])
        self.assertEqual(status["cache_scope"], "")

    def test_reorder_preserves_explicit_selection_and_rename_invalidates_it(self):
        self._write_config(self.WORK + self.RELAY)
        original = self.manager.public_status()
        self.assertEqual(original["account_name"], "工作号")
        self._write_config(self.RELAY + self.WORK)
        self.assertEqual(self.manager.public_status()["account_name"], "团队 + 中转")
        self.assertEqual(self.manager.public_status("工作号")["cache_scope"], original["cache_scope"])
        self._write_config(self.RELAY + self.WORK.replace("工作号", "日常工作"))
        self.assertTrue(self.manager.public_status("工作号")["account_missing"])
        self.assertEqual(self.manager.public_status("日常工作")["cache_scope"], original["cache_scope"])

    def test_blank_explicit_account_does_not_consume_default_quota(self):
        self._write_accounts()
        handler = self._handler()
        handler._read_body = mock.Mock()
        for parameter in ("account", "account_id"):
            with self.subTest(parameter=parameter):
                handler.path = f"/api/search?{parameter}="
                handler._handle_search()
                response = handler._send_json.call_args.args[0]
                self.assertFalse(response["success"])
                self.assertTrue(response["data"]["account_missing"])
        handler._read_body.assert_not_called()

    def test_multiple_unnamed_accounts_follow_credentials_on_reload(self):
        first = '[[accounts]]\nurl = "https://fofa.info"\nkey = "first-unnamed-test-key"\n'
        second = '[[accounts]]\nname = "  "\nurl = "https://fofa.info"\nkey = "second-unnamed-test-key"\n'
        self._write_config(first + second + self.WORK)
        status = self.manager.public_status()
        first_option, second_option, named_option = status["accounts"]
        first_id, second_id = first_option["id"], second_option["id"]
        self.assertEqual(status["account_id"], first_id)
        self.assertEqual(status["config_issues"], [])
        self.assertEqual(first_option["name"], second_option["name"])
        self.assertTrue(first_option["use_profile_name"])
        self.assertTrue(second_option["use_profile_name"])
        self.assertFalse(named_option["use_profile_name"])
        self.assertEqual(len({first_id, second_id, named_option["id"]}), 3)
        self.assertNotIn("unnamed-test-key", json.dumps(status))

        self._write_config(second + self.WORK + first)
        self.assertEqual(self.manager.public_status()["account_id"], second_id)
        self.assertEqual(self.manager.get_client(account_id=first_id).key, "first-unnamed-test-key")
        handler = self._handler()
        handler.path = "/api/search?account_id=" + urllib.parse.quote(second_id)
        self.assertEqual(handler._require_client(None).key, "second-unnamed-test-key")

        self._write_config(second.replace("second-unnamed", "rotated-unnamed") + first)
        handler._read_body = mock.Mock()
        handler._handle_search()
        response = handler._send_json.call_args.args[0]
        self.assertFalse(response["success"])
        self.assertTrue(response["data"]["account_missing"])
        handler._read_body.assert_not_called()

    def test_duplicate_credentials_allow_named_and_unnamed_options(self):
        unnamed = self.WORK.replace('name = "工作号"\n', "")
        self.path.write_text(unnamed + self.WORK + unnamed, encoding="utf-8")
        status = self.manager.public_status()
        self.assertEqual(status["config_issues"], [])
        ids = [entry["id"] for entry in status["accounts"]]
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(self.manager.get_client("工作号").account_id, ids[1])
        self.assertEqual(
            {self.manager.public_status(account_id=account_id)["cache_scope"] for account_id in ids},
            {status["cache_scope"]},
        )

    def test_unnamed_accounts_use_standard_and_dedicated_profile_interfaces(self):
        self.enterContext(_isolated_account_cache())
        cases = [
            ("fofa.info", {"username": "alice"}, "/api/v1/info/my", "FOFA 官方", "alice", True),
            ("fofa.info", {"username": "  "}, "/api/v1/info/my", "FOFA 官方", "  ", True),
            ("fofa.info", {"username": None}, "/api/v1/info/my", "FOFA 官方", None, True),
            ("fofa.info", {"error": True}, "/api/v1/info/my", "FOFA 官方", None, False),
            ("relay.example", {}, "/api/v1/info/my", "relay.example", None, True),
            ("fafaapi.info", {"valid": True, "todayRemaining": 0}, "/fofaapi/v1/validate-key", "fafaapi.info", None, True),
            ("fafaapi.info", {"valid": True, "username": "relay-user"}, "/fofaapi/v1/validate-key", "fafaapi.info", "relay-user", True),
        ]
        for extension in (".toml", ".json"):
            for index, (host, payload, endpoint, label, username, server_ok) in enumerate(cases):
                with self.subTest(extension=extension, host=host, payload=payload):
                    path = self.path.with_suffix(extension)
                    url, key = f"https://{host}", f"profile-test-key-{extension}-{index}"
                    template = f'[[accounts]]\nurl = "{url}"\nkey = "{key}"\n'
                    if extension == ".json":
                        template = json.dumps({"url": url, "key": key})
                    path.write_text(template, encoding="utf-8")
                    self.manager = fofatoto.ConfigManager(path)
                    status = self.manager.public_status()
                    handler = self._handler()
                    handler.path = "/api/info?account_id=" + urllib.parse.quote(status["account_id"])
                    with mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse(payload)) as upstream:
                        handler._handle_info()
                    upstream.assert_called_once()
                    self.assertEqual(urllib.parse.urlparse(_outbound_url(upstream.call_args.args[0])).path, endpoint)
                    info = handler._send_json.call_args.args[0]["data"]
                    self.assertEqual(info["account_id"], status["account_id"])
                    self.assertTrue(info["configured"])
                    self.assertTrue(info["account_use_profile_name"])
                    self.assertEqual(info["account_name"], label)
                    self.assertEqual(info.get("username"), username)
                    self.assertEqual(info["server_ok"], server_ok)
                    if "todayRemaining" in payload:
                        self.assertEqual(info["today_remaining"], 0)

    def test_standard_account_info_preserves_identity_and_quota_for_relays(self):
        self._write_accounts()
        self.enterContext(_isolated_account_cache())
        handler = self._handler()
        handler._web_auth_check = mock.Mock(return_value=False)

        responses = [
            FakeResponse({"username": "alice", "remain_api_query": 9, "api_key": "test-official-key"}),
            FakeResponse({
                "username": "alice", "avatar": "https://relay.example/avatar.png",
                "nickname": "备用昵称", "isvip": True, "vip_level": 2,
                "remain_api_query": 0, "remain_api_data": 1200, "api_key": "test-relay-key",
                "source": "platform", "relay": True,
            }),
        ]
        with mock.patch.object(urllib.request, "urlopen", side_effect=responses):
            handler.path = "/api/info?account=" + urllib.parse.quote("工作号")
            handler.do_GET()
            official = handler._send_json.call_args.args[0]["data"]
            handler.path = "/api/info?account=" + urllib.parse.quote("团队 + 中转")
            handler.do_GET()
            relay = handler._send_json.call_args.args[0]["data"]
        self.assertEqual(official["account_name"], "工作号")
        self.assertEqual(relay["account_name"], "团队 + 中转")
        self.assertEqual(official["username"], "alice")
        self.assertEqual(relay["username"], "alice")
        self.assertEqual(relay["avatar"], "https://relay.example/avatar.png")
        self.assertEqual(relay["nickname"], "备用昵称")
        self.assertEqual(relay["remain_api_query"], 0)
        self.assertEqual(relay["remain_api_data"], 1200)
        self.assertNotIn("relay", relay)
        self.assertNotIn("test-official-key", json.dumps(official))
        self.assertNotIn("test-relay-key", json.dumps(relay))

    def test_hunter_account_info_uses_its_own_credential_scope(self):
        self.path.write_text(
            'default_account = "Hunter"\n'
            '[[accounts]]\nname = "FOFA"\nurl = "https://hunter.qianxin.com"\nkey = "test+key/example"\n'
            '[[accounts]]\nname = "Hunter"\nprovider = "hunter"\nkey = "test+key/example"\n',
            encoding="utf-8",
        )
        self.enterContext(_isolated_account_cache())
        handler = self._handler()
        handler._web_auth_check = mock.Mock(return_value=False)
        responses = [
            FakeResponse({"remain_api_query": 19}),
            FakeResponse({"code": 200, "data": {
                "type": "个人账号", "rest_equity_point": 0, "rest_free_point": 0, "day_free_point": 500,
                "personal_info": {"username": "测试用户", "phone": "test-phone", "is_charge": False},
            }}),
        ]
        with mock.patch.object(urllib.request, "urlopen", side_effect=responses) as upstream:
            handler.path = "/api/info?account=FOFA"
            handler.do_GET()
            fofa = handler._send_json.call_args.args[0]["data"]
            handler.path = "/api/info?account=Hunter"
            handler.do_GET()
            handler.do_GET()
            hunter = handler._send_json.call_args.args[0]["data"]

        self.assertEqual(upstream.call_count, 2)
        self.assertEqual(
            _outbound_url(upstream.call_args.args[0]),
            "https://hunter.qianxin.com/openApi/userInfo?api-key=test%2Bkey%2Fexample",
        )
        self.assertEqual(fofa["remain_api_query"], 19)
        self.assertNotEqual(fofa["cache_scope"], hunter["cache_scope"])
        self.assertEqual(fofa["default_account_id"], hunter["account_id"])
        self.assertEqual(hunter["accounts"], fofa["accounts"])
        self.assertEqual(
            [(account["provider"], account["cache_scope"]) for account in hunter["accounts"]],
            [("fofa", fofa["cache_scope"]), ("hunter", hunter["cache_scope"])],
        )
        self.assertEqual(hunter["provider"], "hunter")
        self.assertEqual(hunter["hunter_account_type"], "个人账号")
        self.assertEqual(hunter["rest_equity_point"], 0)
        self.assertEqual(hunter["rest_free_point"], 0)
        self.assertEqual(hunter["day_free_point"], 500)
        self.assertEqual(hunter["username"], "测试用户")
        self.assertEqual(hunter["hunter_phone"], "test-phone")
        self.assertIs(hunter["hunter_is_charge"], False)
        self.assertNotIn("remain_api_query", hunter)
        payload = json.dumps(hunter)
        self.assertNotIn("test+key/example", payload)
        self.assertNotIn("hunter_phone", fofa)

    def test_hunter_enterprise_info_uses_company_account_and_order_times(self):
        self.path.write_text(
            '[[accounts]]\nprovider = "hunter"\nkey = "hunter-test-key"\n', encoding="utf-8",
        )
        self.enterContext(_isolated_account_cache())
        handler = self._handler()
        handler.path = "/api/info"
        payload = {"code": 200, "data": {
            "type": "企业子账号", "rest_equity_point": 9,
            "enterprise_info": {
                "account": "team@example.test",
                "start_time": "2026-01-01 00:00:00",
                "end_time": "2027-01-01 00:00:00",
            },
            "personal_info": {"username": "企业子账号昵称", "phone": "test-subaccount-phone"},
        }}
        with mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse(payload)):
            handler._handle_info()
        info = handler._send_json.call_args.args[0]["data"]
        self.assertEqual(info["username"], "team@example.test")
        self.assertEqual(info["hunter_order_start"], "2026-01-01 00:00:00")
        self.assertEqual(info["hunter_order_end"], "2027-01-01 00:00:00")
        self.assertNotIn("hunter_phone", info)
        self.assertNotIn("hunter_is_charge", info)

    def test_hunter_credentials_are_kept_out_of_fofa_export_routes(self):
        self.path.write_text(
            '[[accounts]]\nprovider = "hunter"\nkey = "hunter-test-key"\n', encoding="utf-8",
        )
        handler = self._handler()
        handler._web_auth_check = mock.Mock(return_value=False)
        handler._read_body = mock.Mock()
        with mock.patch.object(urllib.request, "urlopen") as upstream:
            for route in ("export", "batch"):
                with self.subTest(route=route):
                    handler.path = f"/api/{route}"
                    handler.do_POST()
                    reply = handler._send_json.call_args.args[0]
                    self.assertFalse(reply["success"])
                    self.assertIn("Hunter", reply["error"])
        upstream.assert_not_called()
        handler._read_body.assert_not_called()

    def test_malformed_fofa_preview_fails_and_aggregate_keeps_the_other_source(self):
        self._write_config(self.WORK + '[[accounts]]\nname="Hunter"\nprovider="hunter"\nkey="test-hunter"\n')
        handler = self._handler()
        handler._read_body = mock.Mock(return_value={
            "query": 'port="443"',
            "accounts": {"fofa": "name:工作号", "hunter": "name:Hunter"},
        })
        hunter = fofatoto.SearchStats(total=1, results=[{"ip": "192.0.2.1", "port": 443}])
        with (
            mock.patch.object(urllib.request, "urlopen", side_effect=lambda *a, **kw: FakeResponse({})),
            mock.patch.object(fofatoto.HunterClient, "search", return_value=hunter),
        ):
            handler._handle_search()
            reply = handler._send_json.call_args.args[0]
            self.assertFalse(reply["success"])
            self.assertIn("FOFA", reply["error"])
            handler._handle_aggregate_search()
            reply = handler._send_json.call_args.args[0]
        self.assertTrue(reply["success"])
        data = reply["data"]
        self.assertTrue(data["partial"])
        self.assertIn("FOFA", data["sources"]["fofa"]["error"])
        self.assertIsNone(data["sources"]["fofa"]["total"])
        self.assertEqual([row["source"] for row in data["results"]], ["Hunter"])

    def test_hunter_preview_uses_the_selected_account_and_native_fields(self):
        key = "hunter+preview/key"
        self.path.write_text(
            self.WORK
            + '[[accounts]]\nname = "个人 Hunter"\nprovider = "hunter"\nkey = "first-hunter-key"\n'
            + f'[[accounts]]\nname = "企业 Hunter"\nprovider = "hunter"\nkey = "{key}"\n',
            encoding="utf-8",
        )
        account = self.manager.public_status("企业 Hunter")
        query = 'domain="example.test" && title="预览"'
        fields = "ip,port,web_title,component"
        row = {
            "ip": "192.0.2.9", "port": 443, "web_title": "预览",
            "component": [{"name": "Example", "version": "1.0"}],
        }
        handler = self._handler()
        handler.path = "/api/search?" + urllib.parse.urlencode({"account_id": account["account_id"]})
        handler._web_auth_check = mock.Mock(return_value=False)
        handler._read_body = mock.Mock(
            return_value={"query": query, "size": 500, "fields": fields, "full": True},
        )
        response = FakeResponse({
            "code": 200,
            "data": {"total": 123, "arr": [dict(row, domain="example.test"), dict(row, port=8443)]},
        })
        with mock.patch.object(urllib.request, "urlopen", return_value=response) as upstream:
            handler.do_POST()
        upstream.assert_called_once()
        requested = urllib.parse.urlparse(_outbound_url(upstream.call_args.args[0]))
        self.assertEqual(requested.path, "/openApi/search")
        self.assertEqual(requested.netloc, "hunter.qianxin.com")
        self.assertEqual(
            urllib.parse.parse_qs(requested.query),
            {
                "api-key": [key],
                "search": [base64.urlsafe_b64encode(query.encode()).decode()],
                "page": ["1"], "page_size": ["100"], "is_web": ["3"], "fields": [fields],
            },
        )
        payload = handler._send_json.call_args.args[0]
        self.assertTrue(payload["success"])
        data = payload["data"]
        self.assertEqual(data["provider"], "hunter")
        self.assertEqual(data["account_id"], account["account_id"])
        self.assertEqual(data["cache_scope"], account["cache_scope"])
        self.assertEqual(data["columns"], fields.split(","))
        self.assertEqual(data["total"], 123)
        self.assertEqual(data["unique_ips"], 1)
        self.assertEqual(data["results"], [row, dict(row, port=8443)])
        self.assertNotIn(key, json.dumps(payload))

    def test_hunter_preview_accepts_empty_results_and_uses_default_fields_and_size(self):
        self.path.write_text('[[accounts]]\nprovider = "hunter"\nkey = "hunter-test-key"\n', encoding="utf-8")
        handler = self._handler()
        handler._read_body = mock.Mock(return_value={"query": 'ip="192.0.2.9"'})
        response = FakeResponse({"code": 200, "data": {"total": 0, "arr": None}})
        with mock.patch.object(urllib.request, "urlopen", return_value=response) as upstream:
            handler._handle_search()
        requested = urllib.parse.urlparse(_outbound_url(upstream.call_args.args[0]))
        self.assertEqual(urllib.parse.parse_qs(requested.query)["page_size"], ["10"])
        payload = handler._send_json.call_args.args[0]
        self.assertTrue(payload["success"])
        self.assertEqual(payload["data"]["columns"], fofatoto.HUNTER_DEFAULT_FIELD_LIST)
        self.assertEqual(payload["data"]["results"], [])
        self.assertNotIn("consume_quota", payload["data"])
        self.assertNotIn("rest_quota_text", payload["data"])

    def test_hunter_preview_handles_null_arr_with_positive_total_and_reports_quota(self):
        key = "hunter+quota/key"
        self.path.write_text(f'[[accounts]]\nprovider = "hunter"\nkey = "{key}"\n', encoding="utf-8")
        handler = self._handler()
        handler._read_body = mock.Mock(return_value={"query": 'ip="192.0.2.9"'})
        response = FakeResponse({
            "code": 200,
            "data": {
                "total": 42,
                "arr": None,
                "consume_quota": "消耗积分：0",
                "rest_quota": f"今日剩余积分：0 ({key})",
            },
        })
        with mock.patch.object(urllib.request, "urlopen", return_value=response):
            handler._handle_search()
        payload = handler._send_json.call_args.args[0]
        self.assertTrue(payload["success"])
        data = payload["data"]
        self.assertEqual(data["total"], 42)
        self.assertEqual(data["results"], [])
        self.assertEqual(data["unique_ips"], 0)
        self.assertEqual(data["consume_quota"], 0)
        self.assertEqual(data["consume_quota_text"], "消耗积分：0")
        self.assertEqual(data["rest_quota_text"], "今日剩余积分：0 (***)")
        self.assertNotIn(key, json.dumps(payload))

        client = fofatoto.HunterClient(fofatoto.HUNTER_BASE_URL, key)
        for bad_arr in ("invalid", [123]):
            with (
                self.subTest(bad_arr=bad_arr),
                mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse({"code": 200, "data": {"total": 1, "arr": bad_arr}})),
                self.assertRaisesRegex(fofatoto.FofaAPIError, "arr"),
            ):
                client.search('ip="192.0.2.9"', size=10, fields=["ip"])

    def test_aggregate_forwards_hunter_quota_and_accepts_null_arr_with_positive_total(self):
        self.path.write_text(
            self.WORK + '[[accounts]]\nname = "Hunter"\nprovider = "hunter"\nkey = "hunter-test-key"\n',
            encoding="utf-8",
        )
        handler = self._handler()
        handler._read_body = mock.Mock(return_value={
            "query": 'port="443"', "syntax": "fofa",
            "accounts": {"fofa": "name:工作号", "hunter": "name:Hunter"},
        })
        fofa_resp = FakeResponse({
            "error": False,
            "size": 1,
            "results": [[
                "https://sub.example.test", "192.0.2.9", "443", "https", "tcp",
                "example.test", "Demo", "HTTP/1.1 302 Found\r\nServer: nginx", "京ICP证030173号", "CN",
            ]],
        })
        hunter_resp = FakeResponse({
            "code": 200,
            "data": {"total": 18, "arr": None, "consume_quota": "消耗积分：10", "rest_quota": "今日剩余积分：90"},
        })
        with mock.patch.object(
            urllib.request,
            "urlopen",
            side_effect=lambda url, timeout=None: hunter_resp if "hunter.qianxin.com" in _outbound_url(url) else fofa_resp,
        ):
            handler._handle_aggregate_search()
        payload = handler._send_json.call_args.args[0]
        self.assertTrue(payload["success"])
        data = payload["data"]
        self.assertFalse(data["partial"])
        hunter_source = data["sources"]["hunter"]
        self.assertEqual(hunter_source["total"], 18)
        self.assertEqual(hunter_source["returned"], 0)
        self.assertEqual(hunter_source["consume_quota"], 10)
        self.assertEqual(hunter_source["consume_quota_text"], "消耗积分：10")
        self.assertEqual(hunter_source["rest_quota_text"], "今日剩余积分：90")
        self.assertEqual([row["source"] for row in data["results"]], ["FOFA"])
        self.assertEqual(data["results"][0]["domain"], "sub.example.test")
        self.assertEqual(data["results"][0]["status_code"], 302)
        self.assertEqual(data["results"][0]["icp"], "京ICP证030173号")
        self.assertEqual(data["results"][0]["country"], "中国")

    def test_hunter_preview_distinguishes_unavailable_ip_counts_from_empty_pages(self):
        self.path.write_text('[[accounts]]\nprovider = "hunter"\nkey = "hunter-test-key"\n', encoding="utf-8")
        handler = self._handler()
        handler._read_body = mock.Mock(return_value={"query": 'web.title="演示"', "fields": "web_title"})
        cases = (([{"web_title": "演示"}], None), ([], 0), ([{"web_title": "演示", "ip": "192.0.2.1"}], 1))
        for rows, expected in cases:
            response = FakeResponse({"code": 200, "data": {"total": len(rows), "arr": rows}})
            with self.subTest(rows=rows), mock.patch.object(urllib.request, "urlopen", return_value=response):
                handler._handle_search()
                data = handler._send_json.call_args.args[0]["data"]
                self.assertEqual(data["unique_ips"], expected)
                self.assertEqual(data["columns"], ["web_title"])

    def test_foreign_syntax_is_converted_for_the_selected_preview_account(self):
        self.path.write_text(
            self.WORK + '[[accounts]]\nname = "Hunter"\nprovider = "hunter"\nkey = "hunter-test-key"\n',
            encoding="utf-8",
        )
        cases = (
            ("Hunter", "fofa", 'title="预览" && port=443', "search", '/openApi/search',
             'web.title="预览" && ip.port="443"', {"code": 200, "data": {"total": 0, "arr": []}}),
            ("工作号", "hunter", 'domain="baidu.com" && ip.port=443', "qbase64", '/api/v1/search/all',
             'host="baidu.com" && port="443"', {"error": False, "size": 0, "results": []}),
        )
        for name, syntax, query, parameter, endpoint, expected, payload in cases:
            with self.subTest(syntax=syntax):
                handler = self._handler()
                handler.path = "/api/search?" + urllib.parse.urlencode({"account": name})
                handler._read_body = mock.Mock(return_value={"query": query, "syntax": syntax, "fields": "ip"})
                with mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse(payload)) as upstream:
                    handler.do_POST()
                upstream.assert_called_once()
                url = urllib.parse.urlparse(_outbound_url(upstream.call_args.args[0]))
                encoded = urllib.parse.parse_qs(url.query)[parameter][0]
                self.assertEqual(url.path, endpoint)
                self.assertEqual(base64.urlsafe_b64decode(encoded).decode(), expected)
                self.assertTrue(handler._send_json.call_args.args[0]["success"])

    def test_failed_conversion_does_not_query_the_upstream(self):
        self._write_accounts()
        handler = self._handler()
        handler._read_body = mock.Mock(return_value={"query": 'domain=="example.test"', "syntax": "hunter"})
        with mock.patch.object(urllib.request, "urlopen") as upstream:
            handler._handle_search()
        upstream.assert_not_called()
        payload = handler._send_json.call_args.args[0]
        self.assertFalse(payload["success"])
        self.assertIn("域名包含查询", payload["error"])

    def test_local_converter_works_without_search_accounts(self):
        self.path.write_text("", encoding="utf-8")
        handler = self._handler()
        handler.path = "/api/query/convert"
        handler._read_body = mock.Mock(return_value={"query": 'title="预览"', "source": "fofa", "target": "hunter"})
        with mock.patch.object(urllib.request, "urlopen") as upstream:
            handler.do_POST()
        upstream.assert_not_called()
        self.assertEqual(
            handler._send_json.call_args.args[0],
            {"success": True, "data": {"query": 'web.title="预览"'}},
        )
        handler._read_body = mock.Mock(return_value={
            "query": 'web.title=""', "source": "hunter", "target": "fofa", "allow_empty": True,
        })
        handler.do_POST()
        self.assertEqual(
            handler._send_json.call_args.args[0],
            {"success": True, "data": {"query": 'title=""'}},
        )
        handler._read_body.side_effect = fofatoto.FofaAPIError("Invalid request body")
        handler.do_POST()
        self.assertFalse(handler._send_json.call_args.args[0]["success"])

    def test_preview_does_not_use_rotated_credentials_for_an_inflight_selection(self):
        config = self.WORK + '[[accounts]]\nname = "Hunter"\nprovider = "hunter"\nkey = "old-test-key"\n'
        self.path.write_text(config, encoding="utf-8")
        previous = self.manager.public_status("Hunter")
        fofa = self.manager.public_status("工作号")
        self.path.write_text(config.replace("old-test-key", "new-longer-test-key"), encoding="utf-8")
        query = 'ip="192.0.2.9"'
        handler = self._handler()
        handler.path = "/api/search?account=Hunter"
        handler._read_body = mock.Mock(return_value={"query": query, "account_scope": previous["cache_scope"]})
        with mock.patch.object(urllib.request, "urlopen") as upstream:
            handler.do_POST()
            upstream.assert_not_called()
            reply = handler._send_json.call_args.args[0]
            self.assertFalse(reply["success"])
            self.assertIn("账号配置已更新", reply["error"])

            handler.path = "/api/search/aggregate"
            handler._read_body.return_value = {
                "query": query, "accounts": {"hunter": previous["account_id"], "fofa": fofa["account_id"]},
                "account_scopes": {"hunter": previous["cache_scope"], "fofa": fofa["cache_scope"]},
            }
            upstream.return_value = FakeResponse({"error": False, "size": 0, "results": []})
            handler.do_POST()
            upstream.assert_called_once()
            self.assertEqual(urllib.parse.urlparse(_outbound_url(upstream.call_args.args[0])).netloc, "fofa.info")
            reply = handler._send_json.call_args.args[0]
            self.assertTrue(reply["success"])
            self.assertTrue(reply["data"]["partial"])
            self.assertEqual(reply["data"]["sources"]["fofa"]["total"], 0)
            self.assertIn("账号配置已更新", reply["data"]["sources"]["hunter"]["error"])

    def test_aggregate_dispatches_both_accounts_concurrently_and_reports_separate_totals(self):
        self.path.write_text(
            self.WORK
            + '[[accounts]]\nname = "Hunter"\nprovider = "hunter"\nkey = "hunter-test-key"\n',
            encoding="utf-8",
        )
        handler = self._handler()
        handler.path = "/api/search/aggregate"
        handler._read_body = mock.Mock(return_value={
            "query": 'domain="example.test" && ip.port=443',
            "syntax": "hunter", "accounts": {"fofa": "name:工作号", "hunter": "name:Hunter"},
            "size": 5000, "fields": "title",
        })
        barrier = threading.Barrier(2)
        endpoint = {"ip": "192.0.2.9", "port": "443", "protocol": "https", "base_protocol": "tcp"}

        def fofa_search(client, query, **params):
            barrier.wait(timeout=3)
            self.assertEqual(client.key, "test-official-key")
            self.assertEqual(query, 'host="example.test" && port="443"')
            self.assertEqual(params["size"], 2000)
            self.assertIn("host", params["fields"].split(","))
            self.assertIn("title", params["fields"].split(","))
            return fofatoto.SearchStats(total=142, results=[make_result(host="example.test", **endpoint)])

        def hunter_search(client, query, **params):
            barrier.wait(timeout=3)
            self.assertEqual(client.key, "hunter-test-key")
            self.assertEqual(query, 'domain="example.test" && ip.port=443')
            self.assertEqual(params["size"], 2000)
            self.assertIn("web_title", params["fields"])
            return fofatoto.SearchStats(
                total=102, results=[dict(endpoint, url="https://example.test", web_title="演示站点")],
            )

        with (
            mock.patch.object(fofatoto.FofaClient, "search", autospec=True, side_effect=fofa_search) as fofa,
            mock.patch.object(fofatoto.HunterClient, "search", autospec=True, side_effect=hunter_search) as hunter,
        ):
            handler.do_POST()
        fofa.assert_called_once()
        hunter.assert_called_once()
        payload = handler._send_json.call_args.args[0]
        self.assertTrue(payload["success"])
        data = payload["data"]
        self.assertEqual(data["provider"], "aggregate")
        self.assertFalse(data["partial"], data["sources"])
        self.assertEqual(data["columns"], ["source", "title"])
        self.assertEqual([source["total"] for source in data["sources"].values()], [142, 102])
        self.assertEqual([source["returned"] for source in data["sources"].values()], [1, 1])
        self.assertEqual(data["sources"]["hunter"]["cache_scope"], self.manager.public_status("Hunter")["cache_scope"])
        self.assertEqual(data["sources"]["fofa"]["query"], 'host="example.test" && port="443"')
        self.assertEqual(data["sources"]["hunter"]["query"], 'domain="example.test" && ip.port=443')
        self.assertEqual(data["unique_ips"], 1)
        self.assertEqual([(row["source"], row["title"]) for row in data["results"]], [("FOFA / Hunter", "演示站点")])

    def test_query_convert_and_aggregate_support_icon_pairs(self):
        self.path.write_text(
            self.WORK + '[[accounts]]\nname = "Hunter"\nprovider = "hunter"\nkey = "hunter-test-key"\n',
            encoding="utf-8",
        )
        md5 = "fedcba9876543210fedcba9876543210"
        pairs = {"-424242": md5}
        handler = self._handler()
        handler.path = "/api/query/convert"
        handler._read_body = mock.Mock(return_value={
            "query": 'icon_hash="-424242" && region="Guangdong"',
            "source": "fofa", "target": "hunter", "icon_pairs": pairs,
        })
        handler.do_POST()
        self.assertEqual(
            handler._send_json.call_args.args[0],
            {"success": True, "data": {"query": f'web.icon="{md5}" && ip.province="广东"'}},
        )

        handler.path = "/api/search/aggregate"
        handler._read_body = mock.Mock(return_value={
            "query": 'icon_hash="-424242" && city="Dongguan"',
            "syntax": "fofa", "icon_pairs": pairs,
            "accounts": {"fofa": "name:工作号", "hunter": "name:Hunter"},
        })
        fofa_seen, hunter_seen, seen_sizes = [], [], []

        def fake_fofa(client, query, **params):
            fofa_seen.append(query)
            seen_sizes.append(("fofa", params["size"]))
            return fofatoto.SearchStats(total=1, results=[])

        def fake_hunter(client, query, **params):
            hunter_seen.append(query)
            seen_sizes.append(("hunter", params["size"]))
            return fofatoto.SearchStats(total=2, results=[])

        with (
            mock.patch.object(fofatoto.FofaClient, "search", autospec=True, side_effect=fake_fofa),
            mock.patch.object(fofatoto.HunterClient, "search", autospec=True, side_effect=fake_hunter),
        ):
            handler.do_POST()
        payload = handler._send_json.call_args.args[0]
        self.assertTrue(payload["success"])
        self.assertEqual(fofa_seen, ['icon_hash="-424242" && city="Dongguan"'])
        self.assertEqual(hunter_seen, [f'web.icon="{md5}" && ip.city="东莞"'])
        self.assertEqual(dict(seen_sizes), {"fofa": 10, "hunter": 10})
        self.assertEqual(payload["data"]["sources"]["fofa"]["query"], fofa_seen[0])
        self.assertEqual(payload["data"]["sources"]["hunter"]["query"], hunter_seen[0])

        # 聚合响应保留查询语句中的 key= 字面量（不破坏缓存键和 tooltip），但仍脱敏真实凭据
        handler._read_body = mock.Mock(return_value={
            "query": 'header="api_key=demo" && banner="key=123"',
            "syntax": "fofa",
            "accounts": {"fofa": "name:工作号", "hunter": "name:Hunter"},
        })
        with (
            mock.patch.object(fofatoto.FofaClient, "search", autospec=True, side_effect=fake_fofa),
            mock.patch.object(fofatoto.HunterClient, "search", autospec=True, side_effect=fake_hunter),
        ):
            handler.do_POST()
        key_payload = handler._send_json.call_args.args[0]
        self.assertTrue(key_payload["success"])
        self.assertEqual(
            key_payload["data"]["sources"]["fofa"]["query"],
            'header="api_key=demo" && banner="key=123"',
        )
        self.assertEqual(
            key_payload["data"]["sources"]["hunter"]["query"],
            'header="api_key=demo" && protocol.banner="key=123"',
        )

        handler._read_body = mock.Mock(return_value={
            "query": 'port="443"', "syntax": "fofa", "icon_pairs": "bad",
            "accounts": {"fofa": "name:工作号", "hunter": "name:Hunter"},
        })
        with mock.patch.object(urllib.request, "urlopen") as upstream:
            handler.do_POST()
            upstream.assert_not_called()
        self.assertFalse(handler._send_json.call_args.args[0]["success"])

    def test_aggregate_keeps_native_results_on_conversion_failure_and_redacts_upstream_errors(self):
        self.path.write_text(
            self.WORK + '[[accounts]]\nname = "Hunter"\nprovider = "hunter"\nkey = "hunter-test-key"\n',
            encoding="utf-8",
        )
        handler = self._handler()
        handler._read_body = mock.Mock(return_value={
            "query": 'domain=="example.test"', "syntax": "hunter",
            "accounts": {"fofa": "name:工作号", "hunter": "name:Hunter"},
        })
        stats = fofatoto.SearchStats(total=5, results=[{
            "ip": "192.0.2.9", "url": "https://example.test", "port": 443, "protocol": "https",
        }])
        with (
            mock.patch.object(fofatoto.FofaClient, "search") as fofa,
            mock.patch.object(fofatoto.HunterClient, "search", return_value=stats) as hunter,
        ):
            handler._handle_aggregate_search()
            fofa.assert_not_called()
            hunter.assert_called_once()
            data = handler._send_json.call_args.args[0]["data"]
            self.assertTrue(data["partial"])
            self.assertIn("域名包含查询", data["sources"]["fofa"]["error"])
            self.assertEqual(data["sources"]["hunter"]["total"], 5)
            self.assertEqual(data["results"][0]["source"], "Hunter")

            hunter.side_effect = fofatoto.FofaAPIError("上游错误 hunter-test-key")
            handler._handle_aggregate_search()
            reply = handler._send_json.call_args.args[0]
            self.assertFalse(reply["success"])
            data = reply["data"]
            self.assertFalse(data["partial"])
            self.assertEqual(data["results"], [])
            self.assertEqual(data["sources"]["hunter"]["error"], "上游错误 ***")

    def test_aggregate_does_not_substitute_an_unselected_or_wrong_provider_account(self):
        self._write_accounts()
        handler = self._handler()
        for ids in ({}, {"fofa": "name:missing", "hunter": "name:工作号"}):
            with self.subTest(ids=ids), mock.patch.object(urllib.request, "urlopen") as upstream:
                handler._read_body = mock.Mock(return_value={"query": 'port="443"', "accounts": ids})
                handler._handle_aggregate_search()
                upstream.assert_not_called()
                reply = handler._send_json.call_args.args[0]
                self.assertFalse(reply["success"])
                data = reply["data"]
                self.assertFalse(data["partial"])
                self.assertEqual(data["results"], [])
                self.assertEqual(len([source for source in data["sources"].values() if source["error"]]), 2)

    def test_hunter_preview_rejects_fofa_fields_and_redacts_upstream_errors(self):
        key = "hunter+test/key"
        client = fofatoto.HunterClient(fofatoto.HUNTER_BASE_URL, key)
        query = 'domain="example.test"'
        with mock.patch.object(urllib.request, "urlopen") as upstream:
            with self.assertRaisesRegex(fofatoto.FofaAPIError, "host"):
                client.search(query, size=10, fields=["host"])
            upstream.assert_not_called()

            upstream.return_value = FakeResponse({
                "code": 400, "message": f"语法错误 ({urllib.parse.quote(key, safe='')})",
            })
            with self.assertRaisesRegex(fofatoto.FofaAPIError, r"语法错误 \(\*\*\*\)") as caught:
                client.search(query, size=10, fields=["ip"])
            upstream.assert_called_once()
            self.assertNotIn(key, str(caught.exception))

    def test_hunter_retries_rate_limits_and_extracts_http_error_json(self):
        key = "hunter+retry/key"
        client = fofatoto.HunterClient(fofatoto.HUNTER_BASE_URL, key)
        query = 'ip="192.0.2.9"'
        body_429 = io.BytesIO(json.dumps({"code": 429, "message": f"请求太多 {key}"}).encode("utf-8"))
        http_429 = urllib.error.HTTPError("https://hunter.qianxin.com/openApi/search", 429, "Too Many", {}, body_429)
        ok_search = FakeResponse({"code": 200, "data": {"total": 1, "arr": [{"ip": "192.0.2.9"}]}})
        with (
            mock.patch.object(
                urllib.request,
                "urlopen",
                side_effect=[
                    FakeResponse({"code": 429, "message": "请求太多啦，稍后再试试"}),
                    http_429,
                    ok_search,
                ],
            ) as upstream,
            mock.patch.object(fofatoto.time, "sleep") as sleep,
        ):
            stats = client.search(query, size=10, fields=["ip", "ip"])
        self.assertEqual(stats.total, 1)
        self.assertEqual(upstream.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertTrue(body_429.closed)
        requested = urllib.parse.urlparse(_outbound_url(upstream.call_args.args[0]))
        self.assertEqual(urllib.parse.parse_qs(requested.query)["fields"], ["ip"])

        body_401 = io.BytesIO(json.dumps({"code": 401, "message": f"Key 无效 {key}"}).encode("utf-8"))
        http_401 = urllib.error.HTTPError("https://hunter.qianxin.com/openApi/userInfo", 401, "Unauthorized", {}, body_401)
        with (
            mock.patch.object(urllib.request, "urlopen", side_effect=http_401) as upstream,
            mock.patch.object(fofatoto.time, "sleep") as sleep,
        ):
            with self.assertRaisesRegex(fofatoto.FofaAPIError, r"Key 无效 \*\*\*") as caught:
                client.get_usage()
        upstream.assert_called_once()
        sleep.assert_not_called()
        self.assertTrue(body_401.closed)
        self.assertNotIn(key, str(caught.exception))

        with (
            mock.patch.object(
                urllib.request,
                "urlopen",
                side_effect=[fofatoto.http.client.IncompleteRead(b"{"), ok_search],
            ) as upstream,
            mock.patch.object(fofatoto.time, "sleep") as sleep,
        ):
            stats = client.search(query, size=10, fields=["ip"])
        self.assertEqual(stats.total, 1)
        self.assertEqual(upstream.call_count, 2)
        self.assertEqual(sleep.call_count, 1)

    def test_hunter_multipage_pagination_and_partial_recovery(self):
        key = "hunter+page/key"
        client = fofatoto.HunterClient(fofatoto.HUNTER_BASE_URL, key)
        page1_rows = [{"ip": f"192.0.2.{i % 250 + 1}", "port": 80 + i} for i in range(100)]
        page2_rows = [{"ip": f"198.51.100.{i % 250 + 1}", "port": 80 + i} for i in range(100)]
        short_rows = [{"ip": f"203.0.113.{i + 1}", "port": 443} for i in range(35)]

        # 1. size=20 single page, no sleep
        with (
            mock.patch.object(
                urllib.request, "urlopen",
                return_value=FakeResponse({"code": 200, "data": {"total": 500, "arr": page1_rows[:20], "consume_quota": "消耗积分：20", "rest_quota": "今日剩余积分：480"}}),
            ) as upstream,
            mock.patch.object(fofatoto.time, "sleep") as sleep,
        ):
            stats = client.search('ip.port="80"', size=20, fields=["ip", "port"])
        self.assertEqual(len(stats.results), 20)
        self.assertFalse(stats.partial)
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlparse(_outbound_url(upstream.call_args.args[0])).query)["page_size"], ["20"])
        sleep.assert_not_called()

        # 2. size=200 fetches 2 pages, accumulates quota and keeps latest rest_quota
        with (
            mock.patch.object(
                urllib.request, "urlopen",
                side_effect=[
                    FakeResponse({"code": 200, "data": {"total": 500, "arr": page1_rows, "consume_quota": "消耗积分：100", "rest_quota": "今日剩余积分：400"}}),
                    FakeResponse({"code": 200, "data": {"total": 500, "arr": page2_rows, "consume_quota": "消耗积分：100", "rest_quota": "今日剩余积分：300"}}),
                ],
            ) as upstream,
            mock.patch.object(fofatoto.time, "sleep") as sleep,
        ):
            stats = client.search('ip.port="80"', size=200, fields=["ip", "port"])
        self.assertEqual(upstream.call_count, 2)
        self.assertEqual(sleep.call_count, 1)
        pages_req = [urllib.parse.parse_qs(urllib.parse.urlparse(_outbound_url(c.args[0])).query)["page"][0] for c in upstream.call_args_list]
        self.assertEqual(pages_req, ["1", "2"])
        self.assertEqual(len(stats.results), 200)
        self.assertFalse(stats.partial)
        self.assertEqual(stats.consume_quota, 200)
        self.assertEqual(stats.consume_quota_text, "消耗积分：200")
        self.assertEqual(stats.rest_quota_text, "今日剩余积分：300")

        # 3. size=500 stops early on short page (35 < 100)
        with (
            mock.patch.object(
                urllib.request, "urlopen",
                side_effect=[
                    FakeResponse({"code": 200, "data": {"total": 135, "arr": page1_rows, "consume_quota": "消耗积分：100", "rest_quota": "今日剩余积分：200"}}),
                    FakeResponse({"code": 200, "data": {"total": 135, "arr": short_rows, "consume_quota": "消耗积分：35", "rest_quota": "今日剩余积分：165"}}),
                ],
            ) as upstream,
            mock.patch.object(fofatoto.time, "sleep"),
        ):
            stats = client.search('ip.port="443"', size=500, fields=["ip", "port"])
        self.assertEqual(upstream.call_count, 2)
        self.assertEqual(len(stats.results), 135)
        self.assertFalse(stats.partial)
        self.assertEqual(stats.consume_quota, 135)

        # 3b. size=150 固定 page_size=100 避免第 2 页偏移错位，且不丢弃未选 ip 列时的 unique_ips
        p1_rows = [{"ip": f"192.0.2.{i + 1}", "port": 100 + i} for i in range(100)]
        p2_rows = [{"ip": f"198.51.100.{i + 1}", "port": 200 + i} for i in range(100)]
        with (
            mock.patch.object(
                urllib.request, "urlopen",
                side_effect=[
                    FakeResponse({"code": 200, "data": {"total": 500, "arr": p1_rows, "consume_quota": "消耗积分：100", "rest_quota": "今日剩余积分：400"}}),
                    FakeResponse({"code": 200, "data": {"total": 500, "arr": p2_rows, "consume_quota": "消耗积分：100", "rest_quota": "今日剩余积分：300"}}),
                ],
            ) as upstream,
            mock.patch.object(fofatoto.time, "sleep"),
        ):
            stats = client.search('ip.port="80"', size=150, fields=["port"])
        req_sizes = [urllib.parse.parse_qs(urllib.parse.urlparse(_outbound_url(c.args[0])).query)["page_size"][0] for c in upstream.call_args_list]
        self.assertEqual(req_sizes, ["100", "100"])
        self.assertEqual([r["port"] for r in stats.results], list(range(100, 250)))
        self.assertEqual(stats.unique_ips, 150)

        # 3c. 第 2 页返回 arr: null / [] 时提前结束并标为部分结果
        with (
            mock.patch.object(
                urllib.request, "urlopen",
                side_effect=[
                    FakeResponse({"code": 200, "data": {"total": 500, "arr": page1_rows}}),
                    FakeResponse({"code": 200, "data": {"total": 500, "arr": None}}),
                ],
            ) as upstream,
            mock.patch.object(fofatoto.time, "sleep"),
        ):
            stats = client.search('ip.port="80"', size=200, fields=["ip", "port"])
        self.assertEqual(upstream.call_count, 2)
        self.assertEqual(len(stats.results), 100)
        self.assertTrue(stats.partial)

        # 4. Page 2 error preserves page 1 rows as partial (single search + aggregate)
        self.path.write_text(
            self.WORK + f'[[accounts]]\nname = "Hunter"\nprovider = "hunter"\nkey = "{key}"\n',
            encoding="utf-8",
        )
        single_handler = self._handler()
        single_handler.path = "/api/search?account=" + urllib.parse.quote("Hunter")
        single_handler._read_body = mock.Mock(return_value={
            "query": 'ip.port="443"', "syntax": "hunter", "size": 200, "fields": "ip,port",
        })
        hunter_p1_single = FakeResponse({
            "code": 200,
            "data": {"total": 500, "arr": [{"ip": "198.51.100.9", "port": 443}] * 100, "consume_quota": "消耗积分：100", "rest_quota": "今日剩余积分：0"},
        })
        hunter_p2_err_single = FakeResponse({"code": 400, "message": f"积分不足 {key}"})
        with (
            mock.patch.object(
                urllib.request, "urlopen",
                side_effect=[hunter_p1_single, hunter_p2_err_single],
            ),
            mock.patch.object(fofatoto.time, "sleep"),
        ):
            single_handler.do_POST()
        single_payload = single_handler._send_json.call_args.args[0]
        self.assertTrue(single_payload["success"])
        single_data = single_payload["data"]
        self.assertTrue(single_data["partial"])
        self.assertEqual(len(single_data["results"]), 100)
        self.assertIn("积分不足", single_data["partial_error"])
        self.assertNotIn(key, single_data["partial_error"])
        self.assertEqual(single_data["consume_quota"], 100)

        handler = self._handler()
        handler.path = "/api/search/aggregate"
        handler._read_body = mock.Mock(return_value={
            "query": 'port="443"', "syntax": "fofa", "size": 200, "fields": "ip,port",
            "accounts": {"fofa": "name:工作号", "hunter": "name:Hunter"},
        })
        hunter_p1 = FakeResponse({
            "code": 200,
            "data": {"total": 500, "arr": [{"ip": "198.51.100.9", "port": 443, "url": "https://h.example", "protocol": "https", "base_protocol": "tcp"}] * 100, "consume_quota": "消耗积分：100", "rest_quota": "今日剩余积分：0"},
        })
        hunter_p2_err = FakeResponse({"code": 400, "message": f"积分不足 {key}"})
        fofa_ok = FakeResponse({"error": False, "size": 1, "results": [["https://f.example", "192.0.2.9", "443", "https", "tcp"]]})
        hunter_iter = iter([hunter_p1, hunter_p2_err])
        with (
            mock.patch.object(
                urllib.request,
                "urlopen",
                side_effect=lambda url, timeout=None: next(hunter_iter) if "hunter.qianxin.com" in _outbound_url(url) else fofa_ok,
            ),
            mock.patch.object(fofatoto.time, "sleep"),
        ):
            handler.do_POST()
        payload = handler._send_json.call_args.args[0]
        self.assertTrue(payload["success"])
        data = payload["data"]
        self.assertTrue(data["partial"])
        self.assertEqual(data["sources"]["hunter"]["returned"], 100)
        self.assertIn("积分不足", data["sources"]["hunter"]["error"])
        self.assertNotIn(key, data["sources"]["hunter"]["error"])
        self.assertEqual(data["sources"]["hunter"]["consume_quota"], 100)

        ok_usage = FakeResponse({"code": 200, "data": {"type": "企业账号", "rest_equity_point": 88}})
        with (
            mock.patch.object(
                urllib.request,
                "urlopen",
                side_effect=[FakeResponse({"code": 429, "message": "请求太多啦，稍后再试试"}), ok_usage],
            ) as upstream,
            mock.patch.object(fofatoto.time, "sleep") as sleep,
        ):
            usage = client.get_usage()
        self.assertEqual(usage["rest_equity_point"], 88)
        self.assertEqual(upstream.call_count, 2)
        sleep.assert_called_once()

        # JSON 级 5xx（500/502/503/504）自动重试
        for code in (500, "502", 503, 504):
            with (
                self.subTest(json_code=code),
                mock.patch.object(
                    urllib.request,
                    "urlopen",
                    side_effect=[FakeResponse({"code": code, "message": "upstream err"}), ok_usage],
                ) as upstream,
                mock.patch.object(fofatoto.time, "sleep") as sleep,
            ):
                usage = client.get_usage()
            self.assertEqual(usage["rest_equity_point"], 88)
            self.assertEqual(upstream.call_count, 2)
            sleep.assert_called_once()

    def test_hunter_time_range_validation_and_date_window(self):
        for raw, expected in ((None, "1m"), ("", "1m"), ("1m", "1m"), (" 6M ", "6m"), ("1Y", "1y")):
            with self.subTest(raw=raw):
                self.assertEqual(fofatoto._normalize_hunter_time_range(raw), expected)
        for bad in (True, False, 30, "   ", "2y", "all", {}):
            with self.subTest(bad=bad), self.assertRaisesRegex(fofatoto.FofaAPIError, "时间范围"):
                fofatoto._normalize_hunter_time_range(bad)

        self.assertIsNone(fofatoto._hunter_time_window("1m"))
        self.assertEqual(
            fofatoto._hunter_time_window("6m", today=fofatoto.date(2026, 12, 23)),
            ("2026-06-27", "2026-12-23"),
        )
        self.assertEqual(
            fofatoto._hunter_time_window("1y", today=fofatoto.date(2026, 12, 23)),
            ("2025-12-24", "2026-12-23"),
        )
        self.assertEqual(
            fofatoto._hunter_time_window("6m", today=fofatoto.date(2024, 2, 29)),
            ("2023-09-03", "2024-02-29"),
        )
        self.assertEqual(
            fofatoto._hunter_time_window("1y", today=fofatoto.date(2024, 2, 29)),
            ("2023-03-02", "2024-02-29"),
        )
        seen_tz = []
        utc_now = fofatoto.datetime(2026, 12, 23, 18, 0, tzinfo=fofatoto.timezone.utc)

        def fake_now(tz=None):
            seen_tz.append(tz)
            return utc_now.astimezone(tz)

        with mock.patch.object(fofatoto, "datetime") as clock:
            clock.now.side_effect = fake_now
            self.assertEqual(fofatoto._hunter_time_window("1y"), ("2025-12-25", "2026-12-24"))
        self.assertEqual(seen_tz, [fofatoto._HUNTER_TZ])

    def test_hunter_search_and_preview_apply_time_range(self):
        client = fofatoto.HunterClient(fofatoto.HUNTER_BASE_URL, "hunter-test-key")
        ok_resp = FakeResponse({"code": 200, "data": {"total": 1, "arr": [{"ip": "192.0.2.9"}]}})
        with mock.patch.object(urllib.request, "urlopen", return_value=ok_resp) as upstream:
            client.search('ip="192.0.2.9"', size=10, fields=["ip"])
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(_outbound_url(upstream.call_args.args[0])).query)
            self.assertNotIn("start_time", qs)
            self.assertNotIn("end_time", qs)

        fixed_now = fofatoto.datetime(2026, 12, 23, 15, 0, tzinfo=fofatoto._HUNTER_TZ)
        for range_key, expected in (
            ("6m", ("2026-06-27", "2026-12-23")),
            ("1y", ("2025-12-24", "2026-12-23")),
        ):
            with (
                self.subTest(range_key=range_key),
                mock.patch.object(fofatoto, "datetime") as clock,
                mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse({"code": 200, "data": {"total": 1, "arr": [{"ip": "192.0.2.9"}]}})) as upstream,
            ):
                clock.now.return_value = fixed_now
                client.search('ip="192.0.2.9"', size=10, fields=["ip"], time_range=range_key)
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(_outbound_url(upstream.call_args.args[0])).query)
                self.assertEqual((qs["start_time"][0], qs["end_time"][0]), expected)

        # 多页分页期间即使跨越零点，各页也保持同一时间窗口
        p1 = FakeResponse({"code": 200, "data": {"total": 200, "arr": [{"ip": "192.0.2.1"}] * 100}})
        p2 = FakeResponse({"code": 200, "data": {"total": 200, "arr": [{"ip": "192.0.2.2"}] * 100}})
        midnight_times = iter([
            fofatoto.datetime(2026, 12, 23, 23, 59, 59, tzinfo=fofatoto._HUNTER_TZ),
            fofatoto.datetime(2026, 12, 24, 0, 0, 5, tzinfo=fofatoto._HUNTER_TZ),
        ])
        with (
            mock.patch.object(fofatoto, "datetime") as clock,
            mock.patch.object(urllib.request, "urlopen", side_effect=[p1, p2]) as upstream,
            mock.patch.object(fofatoto.time, "sleep"),
        ):
            clock.now.side_effect = lambda tz=None: next(midnight_times)
            stats = client.search('ip="192.0.2.9"', size=200, fields=["ip"], time_range="6m")
        self.assertEqual(len(stats.results), 200)
        self.assertEqual(upstream.call_count, 2)
        for call in upstream.call_args_list:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(_outbound_url(call.args[0])).query)
            self.assertEqual((qs["start_time"][0], qs["end_time"][0]), ("2026-06-27", "2026-12-23"))

        with mock.patch.object(urllib.request, "urlopen") as upstream:
            with self.assertRaisesRegex(fofatoto.FofaAPIError, "时间范围"):
                client.search('ip="192.0.2.9"', size=10, fields=["ip"], time_range="bad")
            upstream.assert_not_called()

        self.path.write_text(
            self.WORK + '[[accounts]]\nname = "Hunter"\nprovider = "hunter"\nkey = "hunter-test-key"\n',
            encoding="utf-8",
        )
        handler = self._handler()
        handler.path = "/api/search?account=" + urllib.parse.quote("Hunter")
        handler._read_body = mock.Mock(return_value={
            "query": 'ip="192.0.2.9"', "syntax": "hunter", "fields": "ip", "hunter_time_range": "6m",
        })
        with mock.patch.object(fofatoto.HunterClient, "search", return_value=fofatoto.SearchStats(total=0, results=[])) as hunter:
            handler.do_POST()
        self.assertTrue(handler._send_json.call_args.args[0]["success"])
        self.assertEqual(hunter.call_args.kwargs["time_range"], "6m")

        handler._read_body = mock.Mock(return_value={
            "query": 'ip="192.0.2.9"', "syntax": "hunter", "fields": "ip", "hunter_time_range": "invalid",
        })
        with mock.patch.object(urllib.request, "urlopen") as upstream:
            handler.do_POST()
            upstream.assert_not_called()
        self.assertFalse(handler._send_json.call_args.args[0]["success"])
        self.assertIn("时间范围", handler._send_json.call_args.args[0]["error"])

        # FOFA 单源查询不受 hunter_time_range 影响
        handler.path = "/api/search?account=" + urllib.parse.quote("工作号")
        handler._read_body = mock.Mock(return_value={
            "query": 'ip="192.0.2.9"', "syntax": "fofa", "fields": "ip", "hunter_time_range": "6m",
        })
        with mock.patch.object(fofatoto.FofaClient, "search", return_value=fofatoto.SearchStats(total=0, results=[])) as fofa:
            handler.do_POST()
        self.assertTrue(handler._send_json.call_args.args[0]["success"])
        fofa.assert_called_once()

        # 聚合模式透传 hunter_time_range 到 Hunter，且非法值在并发请求前拦截
        handler.path = "/api/search/aggregate"
        handler._read_body = mock.Mock(return_value={
            "query": 'ip="192.0.2.9"', "syntax": "fofa", "hunter_time_range": "1y",
            "accounts": {"fofa": "name:工作号", "hunter": "name:Hunter"},
        })
        with (
            mock.patch.object(fofatoto.FofaClient, "search", return_value=fofatoto.SearchStats(total=0, results=[])) as fofa,
            mock.patch.object(fofatoto.HunterClient, "search", return_value=fofatoto.SearchStats(total=0, results=[])) as hunter,
        ):
            handler.do_POST()
        self.assertTrue(handler._send_json.call_args.args[0]["success"])
        fofa.assert_called_once()
        self.assertNotIn("time_range", fofa.call_args.kwargs)
        self.assertEqual(hunter.call_args.kwargs["time_range"], "1y")

        handler._read_body = mock.Mock(return_value={
            "query": 'ip="192.0.2.9"', "syntax": "fofa", "hunter_time_range": "bad",
            "accounts": {"fofa": "name:工作号", "hunter": "name:Hunter"},
        })
        with (
            mock.patch.object(fofatoto.FofaClient, "search") as fofa,
            mock.patch.object(fofatoto.HunterClient, "search") as hunter,
        ):
            handler.do_POST()
            fofa.assert_not_called()
            hunter.assert_not_called()
        self.assertFalse(handler._send_json.call_args.args[0]["success"])
        self.assertIn("时间范围", handler._send_json.call_args.args[0]["error"])

    def test_hunter_preview_limit_supports_up_to_2000(self):
        self.assertEqual(fofatoto.HUNTER_PREVIEW_MAX_SIZE, 2000)
        self.assertEqual(fofatoto._preview_limits("hunter"), (10, 2000))
        self.assertEqual(fofatoto._preview_limits("aggregate"), (10, 2000))
        self.assertEqual(fofatoto._preview_size(1500, "hunter"), 1500)
        self.assertEqual(fofatoto._preview_size(5000, "hunter"), 2000)
        self.assertEqual(fofatoto._preview_size(5000, "aggregate"), 2000)

    def test_hunter_search_and_handlers_stop_on_cancel_or_client_disconnect(self):
        self.assertFalse(fofatoto._client_disconnected(None))
        self.assertFalse(fofatoto._client_disconnected(object()))
        c_sock, s_sock = socket.socketpair()
        self.addCleanup(c_sock.close)
        self.addCleanup(s_sock.close)
        self.assertFalse(fofatoto._client_disconnected(s_sock))
        c_sock.close()
        self.assertTrue(fofatoto.select.select([s_sock], [], [], 1.0)[0])
        self.assertTrue(fofatoto._client_disconnected(s_sock))

        fofa_client = fofatoto.FofaClient("https://fofa.info", "fofa+cancel/key")
        with mock.patch.object(urllib.request, "urlopen") as fofa_upstream:
            with self.assertRaises(KeyboardInterrupt):
                fofa_client.search('ip="192.0.2.9"', size=10, cancel_check=lambda: True)
        fofa_upstream.assert_not_called()
        self.assertEqual(fofa_client._budget().pending, 0)

        key = "hunter+cancel/key"
        client = fofatoto.HunterClient(fofatoto.HUNTER_BASE_URL, key)
        page1_rows = [{"ip": f"192.0.2.{i % 250 + 1}", "port": 80 + i} for i in range(100)]

        # 1. 多页拉取在第 1 页完成后检测到取消标志，直接中断并不再请求第 2 页
        cancelled = False

        def fetch_page1_then_cancel(*_args, **_kwargs):
            nonlocal cancelled
            cancelled = True
            return FakeResponse({"code": 200, "data": {"total": 500, "arr": page1_rows}})

        with (
            mock.patch.object(urllib.request, "urlopen", side_effect=fetch_page1_then_cancel) as upstream,
            mock.patch.object(fofatoto.time, "sleep") as sleep,
        ):
            with self.assertRaises(KeyboardInterrupt):
                client.search('ip.port="80"', size=500, fields=["ip", "port"], cancel_check=lambda: cancelled)
        upstream.assert_called_once()
        sleep.assert_not_called()

        # 2. 限流重试退避期间检测到取消标志，立即唤醒并停止后续重试
        retry_cancelled = False

        def cancel_during_sleep(_seconds):
            nonlocal retry_cancelled
            retry_cancelled = True

        with (
            mock.patch.object(
                urllib.request, "urlopen",
                return_value=FakeResponse({"code": 429, "message": "请求太多"}),
            ) as upstream,
            mock.patch.object(fofatoto.time, "sleep", side_effect=cancel_during_sleep) as sleep,
        ):
            with self.assertRaises(KeyboardInterrupt):
                client.search('ip.port="80"', size=10, fields=["ip"], cancel_check=lambda: retry_cancelled)
        upstream.assert_called_once()
        sleep.assert_called_once()

        # 3. Web 单源与聚合预览接口：浏览器中止请求断开连接时停止后续 Hunter 分页
        self.path.write_text(
            self.WORK + f'[[accounts]]\nname = "Hunter"\nprovider = "hunter"\nkey = "{key}"\n',
            encoding="utf-8",
        )
        c_single, s_single = socket.socketpair()
        self.addCleanup(c_single.close)
        self.addCleanup(s_single.close)
        handler = self._handler()
        handler.connection = s_single
        handler.path = "/api/search?account=Hunter"
        handler._read_body = mock.Mock(return_value={
            "query": 'ip.port="80"', "syntax": "hunter", "size": 500, "fields": "ip,port",
        })
        hunter_calls = 0

        def fake_hunter_http(_req, timeout=None):
            nonlocal hunter_calls
            hunter_calls += 1
            if hunter_calls == 1:
                c_single.close()
                fofatoto.select.select([s_single], [], [], 1.0)
                return FakeResponse({"code": 200, "data": {"total": 500, "arr": page1_rows}})
            raise AssertionError("断开连接后不应继续请求后续分页")

        with mock.patch.object(urllib.request, "urlopen", side_effect=fake_hunter_http):
            with self.assertRaises(ConnectionAbortedError):
                handler.do_POST()
        self.assertEqual(hunter_calls, 1)
        handler._send_json.assert_not_called()

        c_agg, s_agg = socket.socketpair()
        self.addCleanup(c_agg.close)
        self.addCleanup(s_agg.close)
        agg_handler = self._handler()
        agg_handler.connection = s_agg
        agg_handler.path = "/api/search/aggregate"
        agg_handler._read_body = mock.Mock(return_value={
            "query": 'port="80"', "syntax": "fofa", "size": 500, "fields": "ip,port",
            "accounts": {"fofa": "name:工作号", "hunter": "name:Hunter"},
        })
        agg_hunter_calls = 0
        agg_fofa_calls = 0
        fofa_started = threading.Event()

        def fake_agg_http(req, timeout=None):
            nonlocal agg_hunter_calls, agg_fofa_calls
            url = _outbound_url(req)
            if "hunter.qianxin.com" in url:
                agg_hunter_calls += 1
                if agg_hunter_calls == 1:
                    self.assertTrue(fofa_started.wait(timeout=3))
                    c_agg.close()
                    fofatoto.select.select([s_agg], [], [], 1.0)
                    return FakeResponse({
                        "code": 200,
                        "data": {"total": 500, "arr": [{"ip": "198.51.100.9", "port": 80, "url": "https://h.example", "protocol": "http", "base_protocol": "tcp"}] * 100},
                    })
                raise AssertionError("聚合断开连接后不应继续请求 Hunter 后续分页")
            agg_fofa_calls += 1
            fofa_started.set()
            return FakeResponse({"error": False, "size": 1, "results": [["https://f.example", "192.0.2.9", "80", "http", "tcp"]]})

        with mock.patch.object(urllib.request, "urlopen", side_effect=fake_agg_http):
            with self.assertRaises(ConnectionAbortedError):
                agg_handler.do_POST()
        self.assertEqual(agg_hunter_calls, 1)
        self.assertEqual(agg_fofa_calls, 1)
        agg_handler._send_json.assert_not_called()

    def test_aggregate_accepts_null_fields_using_defaults(self):
        self.path.write_text(
            self.WORK + '[[accounts]]\nname = "Hunter"\nprovider = "hunter"\nkey = "hunter-test-key"\n',
            encoding="utf-8",
        )
        handler = self._handler()
        handler._read_body = mock.Mock(return_value={
            "query": 'port="443"', "syntax": "fofa", "fields": None,
            "accounts": {"fofa": "name:工作号", "hunter": "name:Hunter"},
        })
        with (
            mock.patch.object(fofatoto.FofaClient, "search", return_value=fofatoto.SearchStats(total=0, results=[])),
            mock.patch.object(fofatoto.HunterClient, "search", return_value=fofatoto.SearchStats(total=0, results=[])),
        ):
            handler._handle_aggregate_search()
        reply = handler._send_json.call_args.args[0]
        self.assertTrue(reply["success"])
        self.assertEqual(reply["data"]["columns"], ["source", *fofatoto.AGGREGATE_DEFAULT_FIELD_LIST])

    def test_export_and_batch_bind_client_before_config_hot_reload(self):
        self.enterContext(_isolated_account_cache())
        for route, body in (
            ("export", {"query": "q"}),
            ("batch", {"base_query": "q={}", "targets": ["sample"]}),
        ):
            with self.subTest(route=route), _isolated_export_manager():
                config = self._write_accounts()
                handler = self._handler()
                handler.path = f"/api/{route}?account=" + urllib.parse.quote("团队 + 中转")
                handler._web_auth_check = mock.Mock(return_value=False)
                handler._read_body = mock.Mock(return_value=body)
                with mock.patch.object(fofatoto._export_manager, "_start_thread") as start:
                    handler.do_POST()
                task_id, _, args = start.call_args.args
                edited = config.replace("test-relay-key", "rotated-test-relay-key").replace("团队 + 中转", "改名中转")
                self.path.write_text(edited, encoding="utf-8")
                current = self.manager.get_client("改名中转")
                self.assertEqual(current.key, "rotated-test-relay-key")
                bound_client = args[1]
                self.assertEqual(bound_client.key, "test-relay-key")
                self.assertEqual(bound_client.account_name, "团队 + 中转")
                handler.path = f"/api/progress?task_id={task_id}"
                handler.do_GET()
                self.assertEqual(handler._send_json.call_args.args[0]["data"]["account_name"], "团队 + 中转")
                scope = fofatoto._preview_cache_scope(bound_client.base_url, bound_client.key)
                other_scope = self.manager.public_status("工作号")["cache_scope"]
                self.assertNotEqual(scope, other_scope)
                fofatoto._account_cache.note_usage(3, bound_client)
                self.assertGreaterEqual(fofatoto._account_cache._states[scope].rows, 3)
                self.assertNotIn(other_scope, fofatoto._account_cache._states)

    def test_cache_scope_tracks_account_without_exposing_key(self):
        first = self.manager.public_status()
        self.assertRegex(first["cache_scope"], r"^[0-9a-f]{64}$")
        self.assertNotIn("cache-test-key", json.dumps(first))
        self.assertEqual(first["cache_scope"], self.manager.public_status()["cache_scope"])
        self.assertEqual(
            first["cache_scope"], fofatoto._preview_cache_scope("https://fofa.info/", "cache-test-key")
        )
        self.path.write_text(
            self.path.read_text(encoding="utf-8").replace("cache-test-key", "different-cache-test-key"),
            encoding="utf-8",
        )
        self.assertNotEqual(first["cache_scope"], self.manager.public_status()["cache_scope"])
        self.assertNotEqual(first["cache_scope"], fofatoto._preview_cache_scope("https://relay.example", "cache-test-key"))

    def test_unconfigured_account_has_no_cache_scope(self):
        self.path.write_text(fofatoto.DEFAULT_CONFIG_TOML, encoding="utf-8")
        self.assertEqual(self.manager.public_status()["cache_scope"], "")

    def test_config_route_does_not_fetch_account_or_create_client(self):
        handler = self._handler()
        handler.path = "/api/config"
        handler._web_auth_check = mock.Mock(return_value=False)
        with (
            mock.patch.object(fofatoto._ConfiguredAccount, "make_client") as make_client,
            mock.patch.object(fofatoto.FofaClient, "get_usage") as get_usage,
        ):
            handler.do_GET()
        make_client.assert_not_called()
        get_usage.assert_not_called()
        payload = handler._send_json.call_args.args[0]
        self.assertTrue(payload["success"])
        self.assertTrue(payload["data"]["cache_scope"])

    def test_config_route_remains_behind_auth_gate(self):
        self.path.write_text(
            self.WORK + '\n[web_auth]\nenabled = true\nsecret = "web-secret"\n',
            encoding="utf-8",
        )
        handler = self._handler()
        handler.path = "/api/config"
        handler.headers = {}
        handler.do_GET()
        self.assertEqual(handler._send_json.call_args.args[1], 401)
        self.assertNotIn("cache_scope", json.dumps(handler._send_json.call_args.args[0]))

    def test_unauthenticated_manual_reload_does_not_force_a_disk_read(self):
        self.path.write_text(
            self.WORK + '\n[web_auth]\nenabled = true\nsecret = "web-test-secret"\n',
            encoding="utf-8",
        )
        self.assertTrue(self.manager.web_auth_settings()[0])
        handler = self._handler()
        handler.path = "/api/config?reload=1"
        handler.headers = {}
        with mock.patch.object(Path, "read_text", autospec=True) as read_text:
            handler.do_GET()
        read_text.assert_not_called()
        data, status = handler._send_json.call_args.args
        self.assertEqual(status, 401)
        self.assertNotIn("data", data)

    def test_manual_reload_rechecks_permission_using_the_reloaded_secret(self):
        original = self.WORK + '\n[web_auth]\nenabled = true\nsecret = "web-old-secret"\n'
        self.path.write_text(original, encoding="utf-8")
        previous = self.manager.public_status("工作号")
        metadata = self.path.stat()
        changed = original.replace("test-official-key", "test-rotation-key").replace("web-old-", "web-new-")
        self.path.write_text(changed, encoding="utf-8")
        os.utime(self.path, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
        self.assertEqual(self.manager.get_client("工作号").key, "test-official-key")

        handler = self._handler()
        handler.path = "/api/config?reload=1&account=" + urllib.parse.quote("工作号")
        cookie_name = fofatoto.WEB_AUTH_COOKIE_NAME
        handler.headers = {"Cookie": f"{cookie_name}={fofatoto.generate_web_auth_token('web-old-secret')}"}
        handler.do_GET()
        self.assertEqual(handler._send_json.call_args.args[1], 401)

        handler.headers = {"Cookie": f"{cookie_name}={fofatoto.generate_web_auth_token('web-new-secret')}"}
        handler.do_GET()
        status = handler._send_json.call_args.args[0]["data"]
        self.assertEqual(status["account_id"], previous["account_id"])
        self.assertNotEqual(status["cache_scope"], previous["cache_scope"])
        self.assertGreater(status["config_revision"], previous["config_revision"])
        self.assertEqual(self.manager.get_client("工作号").key, "test-rotation-key")

    def test_atomic_replacement_with_same_metadata_is_reloaded(self):
        self.path.write_text(self.WORK, encoding="utf-8")
        self.assertEqual(self.manager.get_client().key, "test-official-key")
        metadata = self.path.stat()
        replacement = self.path.with_suffix(".new")
        replacement.write_text(
            self.WORK.replace("test-official-key", "test-rotation-key"), encoding="utf-8"
        )
        os.utime(replacement, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
        replacement.replace(self.path)
        self.assertEqual(self.manager.get_client().key, "test-rotation-key")

    def test_forced_parse_error_is_preserved_and_retried_on_normal_reads(self):
        self.path.write_text(self.WORK, encoding="utf-8")
        original = self.manager.public_status()
        metadata = self.path.stat()
        broken = self.WORK.replace('key = "', "key =  ", 1)
        self.path.write_text(broken, encoding="utf-8")
        os.utime(self.path, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
        with mock.patch.object(sys, "stderr", io.StringIO()):
            self.manager.load(force=True)
            status = self.manager.public_status()
        self.assertIn("沿用上一次成功读取的配置", status["config_issues"][0])
        self.assertEqual(status["cache_scope"], original["cache_scope"])

    def test_search_response_identifies_its_actual_query_account(self):
        handler = self._handler()
        client = fofatoto.FofaClient(
            "https://relay.example", "query-key", account_name="工作号", account_id="name:工作号"
        )
        client.search = mock.Mock(return_value=fofatoto.SearchStats(
            total=1, results=[make_result(host="a.example")],
        ))
        handler._require_client = mock.Mock(return_value=client)
        handler._read_body = mock.Mock(return_value={"query": "q", "fields": "host"})
        handler._handle_search()
        payload = handler._send_json.call_args.args[0]
        self.assertTrue(payload["success"])
        self.assertEqual(payload["data"]["provider"], "fofa")
        self.assertEqual(payload["data"]["account_name"], "工作号")
        self.assertEqual(payload["data"]["account_id"], "name:工作号")
        scope = payload["data"]["cache_scope"]
        self.assertEqual(scope, fofatoto._preview_cache_scope(client.base_url, client.key))
        self.assertNotEqual(scope, self.manager.public_status()["cache_scope"])
        self.assertNotIn(client.key, json.dumps(payload))

    def test_download_does_not_enter_browser_http_cache(self):
        handler = self._handler()
        handler.send_response = mock.Mock()
        handler.send_header = mock.Mock()
        handler.end_headers = mock.Mock()
        handler.wfile = io.BytesIO()
        output = Path(self._tmp.name) / "export.json"
        output.write_bytes(b'[{"host":"a.example"}]')
        with output.open("rb") as stream:
            handler._send_file(stream, output.name)
        handler.send_header.assert_any_call("Cache-Control", "no-store")
        handler.send_header.assert_any_call("Content-Length", str(output.stat().st_size))
        self.assertEqual(handler.wfile.getvalue(), output.read_bytes())


class PlaceholderKeyTest(unittest.TestCase):
    def test_example_and_default_keys_are_not_configured(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            cm = fofatoto.ConfigManager(path)
            for key in ("your-fofa-key-here", "your-api-key", "your_fofa_api_key_here", "", "   "):
                with self.subTest(key=key):
                    path.write_text(fofatoto.DEFAULT_CONFIG_TOML.replace("your-fofa-key-here", key), encoding="utf-8")
                    self.assertIsNone(cm.get_client())
            path.write_text(
                fofatoto.DEFAULT_CONFIG_TOML.replace("your-fofa-key-here", "valid-test-key"), encoding="utf-8"
            )
            self.assertEqual(cm.get_client().key, "valid-test-key")


class RequestBodyLimitTest(unittest.TestCase):
    def test_incomplete_and_malformed_json_are_reported_as_request_errors(self):
        handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
        for payload, missing in (
            (b'{}', 1),
            (b'{"secret":"\\ud800"}', 0),
            (b'{"count":1e999}', 0),
            (b'{"values":' + b'[' * 64 + b'0' + b']' * 64 + b'}', 0),
            (b'{"values":' + b'[' * 2000 + b']' * 2000 + b'}', 0),
        ):
            with self.subTest(size=len(payload)), self.assertRaises(fofatoto.FofaAPIError):
                handler.headers = {"Content-Length": str(len(payload) + missing)}
                handler.rfile = io.BytesIO(payload)
                handler._read_body()

    def test_local_json_accepts_normal_nested_values_and_unicode_pairs(self):
        self.assertEqual(
            fofatoto._load_local_json(r'{"name":"\ud83d\ude03","values":[0, {"ok":true}]}'),
            {"name": "😃", "values": [0, {"ok": True}]},
        )

    def test_dynamic_responses_disable_http_caching(self):
        handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
        handler.send_response = mock.Mock()
        handler.end_headers = mock.Mock()
        for send, body in ((handler._send_html, "测试"), (handler._send_json, {"name": "测试"})):
            handler.wfile = io.BytesIO()
            handler.send_header = mock.Mock()
            send(body)
            headers = [c.args for c in handler.send_header.call_args_list if c.args[0] == "Cache-Control"]
            self.assertEqual(headers, [("Cache-Control", "no-store")])
            self.assertIn("测试", handler.wfile.getvalue().decode())

    def test_missing_and_zero(self):
        self.assertEqual(fofatoto._request_body_length(None), 0)
        self.assertEqual(fofatoto._request_body_length(""), 0)
        self.assertEqual(fofatoto._request_body_length("0"), 0)

    def test_accepts_normal_length(self):
        self.assertEqual(fofatoto._request_body_length("128"), 128)

    def test_rejects_negative_and_oversize_and_garbage(self):
        for bad in ("-1", str(fofatoto._MAX_REQUEST_BODY + 1), "nope"):
            with self.assertRaises(fofatoto.FofaAPIError):
                fofatoto._request_body_length(bad)


class WebExportPrivacyTest(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(self.temp)))
        self.manager = self.enterContext(_isolated_export_manager())

    def _snapshot(self, rows, fields):
        artifact = fofatoto._prepare_web_export("fofa_export", rows, fields)
        self.addCleanup(artifact.close)
        return artifact

    def _download(self, fmt):
        handler = object.__new__(fofatoto.FofaWebHandler)
        handler.wfile = io.BytesIO()
        handler.send_header = mock.Mock()
        handler.send_response = mock.Mock()
        handler.end_headers = mock.Mock()
        handler._handle_export_download(urllib.parse.urlparse(f"/api/export/download?task_id=t&format={fmt}"))
        return handler

    def test_completion_creates_only_one_private_snapshot(self):
        self.manager.register(fofatoto.ExportTask("t"))
        rows = [make_result(host="example.test", ip="192.0.2.1")]
        with (
            mock.patch.object(tempfile, "TemporaryFile", wraps=tempfile.TemporaryFile) as temp_file,
            mock.patch.object(fofatoto, "_write_csv_rows") as csv_writer,
            mock.patch.object(fofatoto, "_write_json_rows") as json_writer,
            mock.patch.object(fofatoto, "_write_txt_values") as txt_writer,
        ):
            fofatoto._complete_web_export("t", "host", fofatoto.SearchStats(results=rows))
            temp_file.assert_called_once()
            csv_writer.assert_not_called()
            json_writer.assert_not_called()
            txt_writer.assert_not_called()
        self.assertFalse((self.temp / "fofa_web_exports").exists())
        with self.manager.download("t") as (status, artifact):
            self.assertEqual(status, "done")
            self.addCleanup(artifact.close)
            if os.name == "posix":
                self.assertEqual(os.fstat(artifact._source.fileno()).st_mode & 0o777, 0o600)
        rows.clear()
        with mock.patch.object(fofatoto, "_write_csv_rows", wraps=fofatoto._write_csv_rows) as csv_writer:
            for fmt in ("json", "txt", "csv", "json"):
                handler = self._download(fmt)
                handler.send_response.assert_called_once_with(200)
                handler.send_header.assert_any_call("Cache-Control", "no-store")
                handler.send_header.assert_any_call("Content-Disposition", f'attachment; filename="{artifact.name}.{fmt}"')
                content = handler.wfile.getvalue()
                handler.send_header.assert_any_call("Content-Length", str(len(content)))
                self.assertIn(b"example.test", content)
            csv_writer.assert_called_once()
        artifact.close()
        self.assertEqual(list(self.temp.iterdir()), [])

    def test_download_error_does_not_destroy_snapshot_or_send_a_partial_response(self):
        artifact = self._snapshot([make_result(host="example.test")], "host")
        self.manager.register(fofatoto.ExportTask("t", status="done", artifact=artifact))
        with mock.patch.object(fofatoto, "_write_json_rows", side_effect=OSError("private-path")):
            handler = self._download("json")
        handler.send_response.assert_called_once_with(500)
        self.assertNotIn(b"private-path", handler.wfile.getvalue())
        self.assertEqual(self.manager.snapshot("t")["status"], "done")
        self.assertEqual(json.loads(self._download("json").wfile.getvalue()), [{"host": "example.test"}])

    def test_large_download_spills_and_releases_temporary_file(self):
        text = "测试" * 200000
        artifact = self._snapshot([make_result(host="example.test", title=text)], "title")
        self.manager.register(fofatoto.ExportTask("t", status="done", artifact=artifact))
        before = set(self.temp.iterdir())
        with mock.patch.object(tempfile, "TemporaryFile", wraps=tempfile.TemporaryFile) as temp_file:
            handler = self._download("json")
            temp_file.assert_called_once()
        self.assertEqual(json.loads(handler.wfile.getvalue()), [{"title": text}])
        self.assertEqual(set(self.temp.iterdir()), before)

    def test_empty_and_dynamic_rows_match_cli_bytes_for_all_formats(self):
        rows = [
            make_result(host="a.test", title='标题,\n"换行"', ip="192.0.2.1", port="8443",
                        _extra={"fid": "first", "tag": ["x", "y"]}),
            make_result(ip="192.0.2.2", domain="b.test", _extra={"note": None, "fid": "second"}),
        ]
        for data in ([], rows):
            for fields in ("ip", "domain", "host", "host,title,url,fid,note", ""):
                with self.subTest(fields=fields, rows=len(data)):
                    artifact = self._snapshot(data, fields)
                    for fmt in ("json", "txt", "csv"):
                        path = self.temp / ("expected." + fmt)
                        fofatoto.Exporter(data, fields=fields).write(fmt, path)
                        output = io.BytesIO()
                        artifact.render(fmt, output)
                        self.assertEqual(output.getvalue(), path.read_bytes())

    def test_concurrent_downloads_and_same_second_exports_do_not_mix_rows(self):
        barrier = threading.Barrier(4, timeout=5)
        timestamp = fofatoto.datetime(2026, 1, 1)
        with mock.patch.object(fofatoto, "datetime") as clock:
            clock.now.return_value = timestamp
            artifacts = [self._snapshot([make_result(host=host)], "host")
                         for host in ("first.test", "second.test")]
        self.assertEqual(artifacts[0].name, artifacts[1].name)

        def render(index):
            barrier.wait()
            stream = io.BytesIO()
            artifacts[index % 2].render("csv" if index < 2 else "json", stream)
            return stream.getvalue()

        with ThreadPoolExecutor(max_workers=4) as pool:
            for index, content in enumerate(pool.map(render, range(4))):
                self.assertIn(b"second.test" if index % 2 else b"first.test", content)
                self.assertNotIn(b"first.test" if index % 2 else b"second.test", content)

    def test_failed_snapshot_releases_only_its_own_file(self):
        earlier = self._snapshot([make_result(host="first.test")], "host")
        before = set(self.temp.iterdir())
        with mock.patch.object(fofatoto.gzip.GzipFile, "write", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self._snapshot([make_result(host="second.test")], "host")
        self.assertEqual(set(self.temp.iterdir()), before)
        stream = io.BytesIO()
        earlier.render("json", stream)
        self.assertEqual(json.loads(stream.getvalue()), [{"host": "first.test"}])


class LegacyWebExportCleanupTest(unittest.TestCase):
    def setUp(self):
        local = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = local / "Temp"
        self.folder = self.root / "fofa_web_exports"
        self.folder.mkdir(mode=0o700, parents=True)
        self.enterContext(mock.patch.dict(os.environ, LOCALAPPDATA=str(local)))
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(self.root)))

    def _old(self, name):
        path = self.folder / name
        path.write_text("old", encoding="utf-8")
        old = time.time() - 7200
        os.utime(path, (old, old))
        return path

    def test_web_startup_only_removes_expired_legacy_exports(self):
        old = [self._old("fofa_export_20260101_100000.csv"), self._old("fofa_batch_20260101_100001_2.txt")]
        keep = [self._old("unrelated.csv"), self._old("fofa_export_20260101_100000.json.bak")]
        recent = self.folder / "fofa_batch_20260101_100002.json"
        recent.touch()
        old_dir = self.folder / "fofa_export_20260101_100003.csv"
        old_dir.mkdir()
        manager = mock.Mock()
        snap = manager.snapshot.return_value
        snap.web_auth_settings.return_value = (False, "", "")
        snap.icon_settings.return_value = (False, "")
        with (
            mock.patch.object(fofatoto, "_FofaHTTPServer") as http,
            mock.patch.object(fofatoto, "announce_update"),
            mock.patch.object(fofatoto.FofaWebHandler, "config_manager", None, create=True),
            mock.patch.object(fofatoto.FofaWebHandler, "listen_host", "127.0.0.1", create=True),
            _isolated_export_manager(),
            mock.patch.object(sys, "stdout", io.StringIO()),
        ):
            http.return_value.server_address = ("127.0.0.1", 17380)
            http.return_value.serve_forever.side_effect = KeyboardInterrupt
            fofatoto.FofaWebServer(manager, port=17380, auto_open=False).start()
        self.assertTrue(all(not path.exists() for path in old))
        self.assertTrue(all(path.exists() for path in keep + [recent, old_dir]))

    def test_skip_links_and_retry_busy_file_on_next_start(self):
        target = self._old("fofa_batch_20260101_100004.json")
        linked = self.folder / "fofa_batch_20260101_100005.json"
        os.link(target, linked)
        busy = self._old("fofa_export_20260101_100006.txt")
        with mock.patch.object(os, "unlink", side_effect=PermissionError):
            fofatoto._cleanup_legacy_web_exports()
        self.assertTrue(busy.exists())
        fofatoto._cleanup_legacy_web_exports()
        self.assertFalse(busy.exists())
        self.assertTrue(target.exists() and linked.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX ownership and symlinks")
    def test_skip_other_users_public_directories_and_symlinks(self):
        target = self._old("fofa_export_20260101_100007.csv")
        with mock.patch.object(os, "geteuid", return_value=os.geteuid() + 1):
            fofatoto._cleanup_legacy_web_exports()
        self.assertTrue(target.exists())
        self.folder.chmod(0o755)
        fofatoto._cleanup_legacy_web_exports()
        self.assertTrue(target.exists())
        self.folder.chmod(0o700)
        moved = self.root / "unrelated"
        self.folder.rename(moved)
        self.folder.symlink_to(moved, target_is_directory=True)
        fofatoto._cleanup_legacy_web_exports()
        self.assertTrue(target.exists())

    @unittest.skipUnless(os.name == "nt", "Windows per-user temp directory")
    def test_skip_custom_windows_temp_root(self):
        target = self._old("fofa_export_20260101_100007.csv")
        with mock.patch.dict(os.environ, LOCALAPPDATA=str(self.root / "another")):
            fofatoto._cleanup_legacy_web_exports()
        self.assertTrue(target.exists())


class VersionSyncTest(unittest.TestCase):
    """APP_VERSION / pyproject.toml / uv.lock 三处一致（AGENTS.md 约定）"""

    def test_versions_in_sync(self):
        root = Path(__file__).parent
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
        versions = [pkg["version"] for pkg in lock["package"] if pkg["name"] == project["name"]]
        self.assertEqual(project["version"], fofatoto.APP_VERSION)
        self.assertEqual(versions, [fofatoto.APP_VERSION])

    def test_version_exits_before_config_or_update_check(self):
        with (
            mock.patch.object(sys, "argv", ["fofatoto.py", "--version"]),
            mock.patch.object(sys, "stdout", io.StringIO()) as stdout,
            mock.patch.object(fofatoto, "ConfigManager") as config,
            mock.patch.object(fofatoto, "announce_update") as update,
            self.assertRaises(SystemExit) as result,
        ):
            fofatoto.main()
        self.assertEqual(result.exception.code, 0)
        self.assertEqual(stdout.getvalue().strip(), f"fofatoto {fofatoto.APP_VERSION}")
        config.assert_not_called()
        update.assert_not_called()


class OutputStreamTest(unittest.TestCase):
    def test_redirect_preserves_chinese_encoding_and_escapes_unavailable_characters(self):
        buf = io.BytesIO()
        with io.TextIOWrapper(buf, encoding="gbk") as stream:
            fofatoto._configure_output_stream(stream)
            self.assertTrue(stream.line_buffering)
            print("配置文件\U0001f600", file=stream)
            self.assertEqual(buf.getvalue().decode("gbk").strip(), r"配置文件\U0001f600")


class CliSmokeTest(unittest.TestCase):
    """CI 复用同一组离线命令检查打包后的入口和参数解析。"""

    def setUp(self):
        binary = os.environ.get("FOFATOTO_TEST_BINARY")
        self.command = (
            [str(Path(binary).resolve(strict=True))] if binary
            else [sys.executable, str(Path(fofatoto.__file__).resolve())]
        )
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cwd = Path(directory.name)

    def run_cli(self, *args, **env):
        return subprocess.run(
            [*self.command, *args], cwd=self.cwd, capture_output=True, timeout=30,
            env={**os.environ, "FOFATOTO_NO_UPDATE_CHECK": "1", **env},
        )

    def test_version(self):
        result = self.run_cli("--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"fofatoto {fofatoto.APP_VERSION}".encode())

    def test_check_first_with_config(self):
        # 空配置预期由程序返回 1，旧版 Nuitka 在进入程序前拦截 -c 并返回 2。
        config = self.cwd / "offline.toml"
        config.write_text("accounts = []\n", encoding="utf-8")
        for flag in ("-c", "--check"):
            with self.subTest(flag=flag):
                result = self.run_cli(flag, "--config", str(config), "--no-update-check")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertNotIn(b"Traceback", result.stderr)
                self.assertIn(b"offline.toml", result.stdout)

    def test_redirected_output_with_western_code_page(self):
        (self.cwd / "offline.toml").write_text("accounts = []\n", encoding="utf-8")
        result = self.run_cli(
            "-c", "--config", "offline.toml", "--no-update-check",
            PYTHONIOENCODING="cp1252", PYTHONUTF8="0",
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertNotIn(b"Traceback", result.stderr)
        self.assertIn("配置文件", result.stdout.decode("utf-8"))
        self.assertIn("未找到有效的 API 凭证", result.stderr.decode("utf-8"))


def _fake_icon_getaddrinfo(dns="public"):
    """图标抓取的 getaddrinfo 替身。默认把所有主机解析成公网地址，避免真实 DNS。"""

    def fake(host, port, *args, **kwargs):
        port_n = 0 if port is None else port
        if dns == "public":
            ips = ["93.184.216.34"]
        elif callable(dns):
            ips = dns(host)
        elif isinstance(dns, dict):
            if host not in dns:
                raise socket.gaierror(8, "Name or service not known")
            ips = dns[host]
        else:
            raise socket.gaierror(8, "Name or service not known")
        if ips is None:
            raise socket.gaierror(8, "Name or service not known")
        if isinstance(ips, str):
            ips = [ips]
        rows = []
        for ip in ips:
            family = socket.AF_INET6 if ":" in str(ip) else socket.AF_INET
            rows.append((family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port_n)))
        if not rows:
            raise socket.gaierror(8, "Name or service not known")
        return rows

    return fake


class FakeHTTPResponse:
    """图标抓取用 urlopen 返回替身（支持 with 上下文与 read(n)）"""

    def __init__(self, data: bytes, url: str, ctype: str = "text/html", status: int = 200, headers=None):
        self._data = data
        self._url = url
        self.status = status
        self.code = status
        self.headers = {"Content-Type": ctype}
        if headers:
            self.headers.update(headers)

    def read(self, n: int = -1) -> bytes:
        return self._data if n is None or n < 0 else self._data[:n]

    def geturl(self) -> str:
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class MurmurHashTest(unittest.TestCase):
    """纯 Python MurmurHash3 x86_32 与 icon_hash（对照 mmh3 输出的固定向量）"""

    VECTORS = [
        (b"", 0),
        (b"f", 728008763),
        (b"fo", 382126120),
        (b"foo", -156908512),
        (b"abcd", 1139631978),
        (b"abcde", -392455434),
        (b"abcdefgh", 1239272644),
    ]

    def test_murmur3_vectors(self):
        for data, expected in self.VECTORS:
            self.assertEqual(fofatoto._murmur3_32(data), expected, data)

    def test_favicon_hash_vectors(self):
        self.assertEqual(fofatoto.favicon_hash(b"f"), "1774577129")
        self.assertEqual(fofatoto.favicon_hash(b"fo"), "510855658")
        self.assertEqual(fofatoto.favicon_hash(b"foo"), "851989093")
        self.assertEqual(fofatoto.favicon_hash(b"abcd"), "1391944941")
        self.assertEqual(fofatoto.favicon_hash(b"abcde"), "-1251247445")
        self.assertEqual(fofatoto.favicon_hash(b"abcdefgh"), "1250291458")

    def test_favicon_hash_uses_newline_wrapped_base64(self):
        # Shodan/FOFA 约定：base64.encodebytes 产生 "Zm9v\n"（含换行），与 b64encode 的 "Zm9v" 哈希不同
        self.assertEqual(fofatoto.favicon_hash(b"foo"), str(fofatoto._murmur3_32(b"Zm9v\n")))
        self.assertNotEqual(fofatoto.favicon_hash(b"foo"), str(fofatoto._murmur3_32(b"Zm9v")))


class BuildIconQueryTest(unittest.TestCase):
    def test_without_extra(self):
        self.assertEqual(fofatoto.build_icon_query("-123"), 'icon_hash="-123"')

    def test_extra_or_never_escapes(self):
        self.assertEqual(
            fofatoto.build_icon_query("5", 'a="1" || b="2"'),
            'icon_hash="5" && (a="1" || b="2")',
        )


class IconLinkParserTest(unittest.TestCase):
    @staticmethod
    def parse(html):
        p = fofatoto._IconLinkParser()
        p.feed(html)
        p.close()
        return p.icon_href

    def test_shortcut_icon_wins(self):
        html = (
            '<link rel="apple-touch-icon" href="a.png">'
            '<link rel="icon" href="b.ico">'
            '<link rel="shortcut icon" href="c.ico">'
        )
        self.assertEqual(self.parse(html), "c.ico")

    def test_icon_over_apple_touch(self):
        html = '<link rel="apple-touch-icon" href="a.png"><link rel="icon" href="b.ico">'
        self.assertEqual(self.parse(html), "b.ico")

    def test_first_wins_same_rank(self):
        html = '<link rel="icon" href="first.ico"><link rel="icon" href="second.ico">'
        self.assertEqual(self.parse(html), "first.ico")

    def test_entity_in_href_decoded(self):
        self.assertEqual(self.parse('<link rel="icon" href="/i?a=1&amp;b=2">'), "/i?a=1&b=2")

    def test_ignores_non_icon(self):
        self.assertIsNone(self.parse('<link rel="stylesheet" href="s.css"><a href="x">y</a>'))
        self.assertIsNone(self.parse("<div>no links</div>"))


class DataUriAndSniffTest(unittest.TestCase):
    def test_decode_data_uri(self):
        self.assertEqual(fofatoto._decode_data_uri("data:image/png;base64,YQ=="), b"a")
        self.assertEqual(fofatoto._decode_data_uri("data:image/svg+xml,%3Csvg%3E"), b"<svg>")

    def test_decode_data_uri_invalid(self):
        # 严格校验：非法字符/截断/缺逗号/空内容/合法字串夹带非法字符显式报错，不再解出垃圾字节冒充成功
        for bad in (
            "data:image/png;base64,!!!",
            # 旧实现（未开 validate）会剥掉 !!! 后解出 b"hello" 冒充成功，此用例检测其回退
            "data:image/png;base64,!!!aGVsbG8=",
            "data:image/png;base64,Y",
            "data:image/png;base64",
            "data:image/png,",
        ):
            with self.assertRaises(fofatoto.IconExtractError):
                fofatoto._decode_data_uri(bad)
        self.assertIsNone(fofatoto._decode_data_uri("/relative.png"))

    def test_decode_data_uri_whitespace_tolerated(self):
        # 换行/空白先剥离再严格校验，合法 base64 不受影响
        b64 = base64.b64encode(b"icon-data").decode()
        wrapped = "\n".join(b64[i : i + 4] for i in range(0, len(b64), 4))
        self.assertEqual(fofatoto._decode_data_uri("data:image/png;base64," + wrapped), b"icon-data")

    def test_content_type_and_sniffing(self):
        self.assertEqual(fofatoto._guess_content_type(b"\x89PNG\r\n"), "image/png")
        self.assertEqual(fofatoto._guess_content_type(b"GIF89a"), "image/gif")
        self.assertEqual(fofatoto._guess_content_type(b"\xff\xd8\xff\xe0"), "image/jpeg")
        self.assertEqual(fofatoto._guess_content_type(b"RIFF\x00\x00\x00\x00WEBPVP8 "), "image/webp")
        self.assertEqual(fofatoto._guess_content_type(b"<svg xmlns=''></svg>"), "image/svg+xml")
        self.assertEqual(fofatoto._guess_content_type(b"\x00\x00\x01\x00rest"), "image/x-icon")
        self.assertTrue(fofatoto._looks_like_icon(b"\x89PNG\r\n", "application/octet-stream"))
        self.assertTrue(fofatoto._looks_like_icon(b"anything", "image/png"))
        self.assertTrue(fofatoto._looks_like_icon(b"<svg/>", ""))
        self.assertFalse(fofatoto._looks_like_icon(b"<!DOCTYPE html>rest", "text/html"))
        self.assertFalse(fofatoto._looks_like_icon(b"", ""))
        # 空响应体即使声明 image/* 也不是图标，避免产出空字节哈希
        self.assertFalse(fofatoto._looks_like_icon(b"", "image/png"))


class ResolveIconTest(unittest.TestCase):
    """resolve_icon 提取管线（monkeypatch urlopen，不发真实请求）"""

    PNG = b"\x89PNG\r\n\x1a\n" + b"rest-of-png"
    ICO = b"\x00\x00\x01\x00" + b"rest-of-ico"

    @staticmethod
    def _run(target, routes, allow_file=True, calls=None, dns="public"):
        def fake_urlopen(req, timeout=None, context=None):
            url = getattr(req, "full_url", req)
            if calls is not None:
                calls.append(url)
            val = routes.get(url)  # 精确匹配请求 URL，避免子串误路由
            if val is None:
                raise urllib.error.URLError("no route for " + url)
            if isinstance(val, Exception):
                raise val
            return val

        with (
            mock.patch.object(socket, "getaddrinfo", _fake_icon_getaddrinfo(dns)),
            mock.patch.object(urllib.request, "urlopen", fake_urlopen),
        ):
            return fofatoto.resolve_icon(target, allow_file=allow_file)

    def test_raw_hash_passthrough(self):
        calls = []
        info = self._run("-247388550", {}, calls=calls)
        self.assertEqual(info["icon_hash"], "-247388550")
        self.assertEqual(info["icon_md5"], "")
        self.assertEqual(info["source"], "hash")
        self.assertEqual(info["icon_bytes"], b"")
        self.assertEqual(calls, [])
        # 超长数字、非 ASCII 数字或带后缀字符串不得走 hash 直通
        for bad_hash in ("1234567890123", "١٢٣", "-123abc"):
            with self.subTest(bad_hash=bad_hash):
                with self.assertRaises(fofatoto.IconExtractError):
                    self._run(bad_hash, {}, allow_file=False)

    def test_local_file(self):
        with tempfile.NamedTemporaryFile(suffix=".ico", delete=False) as fh:
            fh.write(self.ICO)
            path = fh.name
        try:
            info = self._run(path, {}, calls=[])
            self.assertEqual(info["source"], "file")
            self.assertEqual(info["icon_hash"], fofatoto.favicon_hash(self.ICO))
            self.assertEqual(info["icon_md5"], hashlib.md5(self.ICO).hexdigest())
            self.assertEqual(info["icon_size"], len(self.ICO))
        finally:
            os.unlink(path)

    def test_local_file_read_oserror_wrapped_as_extract_error(self):
        # 文件占用/权限等 OSError 包装成 IconExtractError，调用方只需捕获这一种类型
        with tempfile.NamedTemporaryFile(suffix=".ico", delete=False) as fh:
            fh.write(self.ICO)
            path = fh.name
        try:
            with mock.patch.object(
                fofatoto.Path, "read_bytes", side_effect=PermissionError(13, "file locked")
            ):
                with self.assertRaises(fofatoto.IconExtractError) as cm:
                    self._run(path, {})
            self.assertIn("无法读取 icon 文件", str(cm.exception))
            self.assertIn("file locked", str(cm.exception))
        finally:
            os.unlink(path)

    def test_empty_local_file_rejected(self):
        # 零字节文件不产出空字节哈希（icon_hash="0"），与空响应体同规则
        with tempfile.NamedTemporaryFile(suffix=".ico", delete=False) as fh:
            path = fh.name
        try:
            with self.assertRaises(fofatoto.IconExtractError) as cm:
                self._run(path, {})
            self.assertIn("icon 文件为空", str(cm.exception))
        finally:
            os.unlink(path)

    def test_html_link_preferred_over_favicon_ico(self):
        routes = {
            "https://example.com": FakeHTTPResponse(
                b'<html><link rel="shortcut icon" href="/custom.png"></html>',
                "https://example.com/", "text/html",
            ),
            "https://example.com/custom.png": FakeHTTPResponse(
                self.PNG, "https://example.com/custom.png", "image/png"
            ),
        }
        info = self._run("https://example.com", routes)
        self.assertTrue(info["icon_url"].endswith("/custom.png"))
        self.assertEqual(info["icon_bytes"], self.PNG)
        self.assertEqual(info["icon_hash"], fofatoto.favicon_hash(self.PNG))

    def test_rel_priority_icon_over_apple_touch(self):
        routes = {
            "https://example.com": FakeHTTPResponse(
                b'<link rel="apple-touch-icon" href="a.png"><link rel="icon" href="b.png">',
                "https://example.com/", "text/html",
            ),
            "https://example.com/b.png": FakeHTTPResponse(
                self.PNG, "https://example.com/b.png", "image/png"
            ),
        }
        info = self._run("https://example.com", routes)
        self.assertTrue(info["icon_url"].endswith("/b.png"))

    def test_data_uri_link(self):
        b64 = base64.b64encode(self.PNG).decode()
        routes = {
            "https://example.com": FakeHTTPResponse(
                ('<link rel="icon" href="data:image/png;base64,%s">' % b64).encode(),
                "https://example.com/", "text/html",
            ),
        }
        info = self._run("https://example.com", routes)
        self.assertEqual(info["icon_url"], "(data: URI)")
        self.assertEqual(info["icon_bytes"], self.PNG)

    def test_favicon_ico_fallback(self):
        calls = []
        routes = {
            "https://example.com/favicon.ico": FakeHTTPResponse(
                self.ICO, "https://example.com/favicon.ico", "image/x-icon"
            ),
            "https://example.com": FakeHTTPResponse(b"<html>no icon</html>", "https://example.com/", "text/html"),
        }
        info = self._run("https://example.com", routes, calls=calls)
        self.assertTrue(info["icon_url"].endswith("/favicon.ico"))
        self.assertEqual(info["icon_bytes"], self.ICO)
        self.assertTrue(any("favicon.ico" in u for u in calls))

    def test_direct_image_url(self):
        routes = {
            "https://example.com/logo.ico": FakeHTTPResponse(
                self.ICO, "https://example.com/logo.ico", "image/x-icon"
            ),
        }
        info = self._run("https://example.com/logo.ico", routes)
        self.assertEqual(info["icon_bytes"], self.ICO)
        self.assertEqual(info["source"], "url")

    def test_https_falls_back_to_http(self):
        routes = {
            "https://bare-site.com": urllib.error.URLError("connection refused"),
            "http://bare-site.com": FakeHTTPResponse(self.PNG, "http://bare-site.com/icon.png", "image/png"),
        }
        info = self._run("bare-site.com", routes)
        self.assertTrue(info["icon_url"].startswith("http://bare-site.com"))
        self.assertEqual(info["icon_bytes"], self.PNG)

    def test_unsupported_scheme(self):
        cases = (
            ("ftp://user:secret@example.com/hidden.ico", "ftp://example.com", ("secret", "hidden", "user:", "仅支持")),
            ("file:///etc/passwd", "file://", ("passwd", "etc", "仅支持")),
        )
        for target, redacted, leaked in cases:
            with self.subTest(target=target):
                stderr = io.StringIO()
                with mock.patch.object(sys, "stderr", stderr):
                    with self.assertRaises(fofatoto.IconExtractError) as cm:
                        self._run(target, {}, allow_file=False)
                msg = str(cm.exception)
                self.assertEqual(msg, fofatoto._ICON_FETCH_FAIL)
                for piece in leaked:
                    self.assertNotIn(piece, msg)
                self.assertNotIn(target, msg)
                log = stderr.getvalue()
                self.assertIn("(bad-scheme)", log)
                self.assertIn(redacted, log)
                for piece in leaked:
                    self.assertNotIn(piece, log)

        target = "ftp://user:secret@example.com/hidden.ico"
        args = mock.Mock()
        args.icon = target
        stderr = io.StringIO()
        with mock.patch.object(sys, "stderr", stderr):
            with self.assertRaises(SystemExit) as cm:
                fofatoto.handle_icon_mode(mock.Mock(), args)
        self.assertEqual(cm.exception.code, 1)
        text = stderr.getvalue()
        self.assertIn(fofatoto._ICON_FETCH_FAIL, text)
        self.assertIn("(bad-scheme)", text)
        self.assertIn("ftp://example.com", text)
        self.assertNotIn("secret", text)
        self.assertNotIn("hidden", text)
        self.assertNotIn("仅支持", text)

        handler, sent = ApiIconEndpointTest._handler({"target": target})
        with mock.patch.object(fofatoto, "_icon_cache", fofatoto._IconCache()):
            handler._handle_icon()
        self.assertEqual(str(sent["error"]), fofatoto._ICON_FETCH_FAIL)
        self.assertNotIn("secret", str(sent["error"]))
        self.assertNotIn("hidden", str(sent["error"]))
        self.assertNotIn("ftp://", str(sent["error"]))

    def test_allow_file_false_never_reads_local(self):
        with tempfile.NamedTemporaryFile(suffix=".ico", delete=False) as fh:
            fh.write(self.ICO)
            path = fh.name

        def fake_urlopen(req, timeout=None, context=None):
            raise urllib.error.URLError("network disabled")

        try:
            with (
                mock.patch.object(socket, "getaddrinfo", _fake_icon_getaddrinfo()),
                mock.patch.object(urllib.request, "urlopen", fake_urlopen),
            ):
                with self.assertRaises(fofatoto.IconExtractError) as cm:
                    fofatoto.resolve_icon(path, allow_file=False)
            msg = str(cm.exception)
            self.assertEqual(msg, fofatoto._ICON_FETCH_FAIL)
            self.assertNotIn(path, msg)
            self.assertNotIn("https://", msg)
            self.assertNotIn("http://", msg)
        finally:
            os.unlink(path)

    def test_dns_error_classified(self):
        # 连接阶段的解析失败与超时、拒绝使用同一句，不回显主机名
        routes = {
            "https://does-not-exist.example": urllib.error.URLError(socket.gaierror(-2, "Name or service not known")),
        }
        with self.assertRaises(fofatoto.IconExtractError) as cm:
            self._run("https://does-not-exist.example", routes)
        msg = str(cm.exception)
        self.assertEqual(msg, fofatoto._ICON_FETCH_FAIL)
        self.assertNotIn("does-not-exist.example", msg)
        self.assertNotIn("域名解析失败", msg)

    def test_direct_image_uses_icon_limit_html_uses_html_limit(self):
        # PR #2 复核意见：2–5MB 直接图片按图标上限放行，HTML 单独施加小上限。
        # 超限对调用方只有「图标抓取失败」，不回页面地址或跳转后的地址。
        big_img = b"\x89PNG\r\n\x1a\n" + b"x" * 150
        big_html = b"<html>" + b"y" * 150 + b"</html>"
        routes = {
            "https://example.com/img.png": FakeHTTPResponse(big_img, "https://example.com/img.png", "image/png"),
            "https://example.com/page": FakeHTTPResponse(big_html, "https://example.com/page", "text/html"),
        }
        secret = "https://user:s3cret@cdn.example/private/page?token=abc"
        redirected = {
            "https://example.com/start": FakeHTTPResponse(
                b"",
                "https://example.com/start",
                status=302,
                headers={"Location": secret},
            ),
            secret: FakeHTTPResponse(big_html, secret, "text/html"),
        }
        with mock.patch.object(fofatoto, "_MAX_HTML_BYTES", 100), mock.patch.object(
            fofatoto, "_MAX_ICON_BYTES", 1000
        ):
            info = self._run("https://example.com/img.png", routes)
            self.assertEqual(info["icon_size"], len(big_img))
            stderr = io.StringIO()
            with mock.patch.object(sys, "stderr", stderr):
                with self.assertRaises(fofatoto.IconExtractError) as cm:
                    self._run("https://example.com/page", routes)
            msg = str(cm.exception)
            self.assertEqual(msg, fofatoto._ICON_FETCH_FAIL)
            self.assertNotIn("example.com", msg)
            self.assertNotIn("page", msg)
            self.assertNotIn("HTML", msg)
            self.assertNotIn("超过大小上限", msg)
            log = stderr.getvalue()
            self.assertIn("(html-size)", log)
            self.assertIn("https://example.com", log)
            self.assertNotIn("/page", log)

            stderr = io.StringIO()
            with mock.patch.object(sys, "stderr", stderr):
                with self.assertRaises(fofatoto.IconExtractError) as cm:
                    self._run(
                        "https://example.com/start",
                        redirected,
                        dns={"example.com": "93.184.216.34", "cdn.example": "93.184.216.34"},
                    )
            msg = str(cm.exception)
            self.assertEqual(msg, fofatoto._ICON_FETCH_FAIL)
            log = stderr.getvalue()
            for leaked in ("s3cret", "private", "token", "user:", "cdn.example", "超过大小上限"):
                self.assertNotIn(leaked, msg)
            self.assertIn("(html-size)", log)
            self.assertIn("https://cdn.example", log)
            for leaked in ("s3cret", "private", "token", "user:", "/private", "token"):
                self.assertNotIn(leaked, log)

    def test_icon_fetch_limit_enforced(self):
        huge = b"\x00\x00\x01\x00" + b"x" * 200
        routes = {"https://example.com/logo.ico": FakeHTTPResponse(huge, "https://example.com/logo.ico", "image/x-icon")}
        with mock.patch.object(fofatoto, "_MAX_ICON_BYTES", 100):
            with self.assertRaises(fofatoto.IconExtractError) as cm:
                self._run("https://example.com/logo.ico", routes)
            msg = str(cm.exception)
            self.assertEqual(msg, fofatoto._ICON_FETCH_FAIL)
            self.assertNotIn("example.com", msg)
            self.assertNotIn("logo.ico", msg)

    def test_dead_link_falls_back_to_favicon_ico(self):
        calls = []
        routes = {
            "https://example.com": FakeHTTPResponse(
                b'<html><link rel="icon" href="/dead.png"></html>',
                "https://example.com/", "text/html",
            ),
            "https://example.com/dead.png": urllib.error.HTTPError(
                "https://example.com/dead.png", 404, "Not Found", None, None
            ),
            "https://example.com/favicon.ico": FakeHTTPResponse(
                self.ICO, "https://example.com/favicon.ico", "image/x-icon"
            ),
        }
        info = self._run("https://example.com", routes, calls=calls)
        self.assertIn("https://example.com/dead.png", calls)
        self.assertTrue(info["icon_url"].endswith("/favicon.ico"))
        self.assertEqual(info["icon_hash"], fofatoto.favicon_hash(self.ICO))

    def test_corrupted_data_uri_link_does_not_mint_garbage_hash(self):
        # 严格 base64 校验：损坏的 data URI 候选按失败走回退，而不是解出垃圾字节当成功。
        # 载荷取 "@@" + 合法 base64 + "@@"：未开 validate 的旧实现会剥掉 @ 后解出
        # junk 字节冒充成功（icon_url 为 "(data: URI)"），严格校验则报错走回退——
        # 端到端据此检测 validate=True 是否被回退。
        junk_b64 = base64.b64encode(b"junk-data").decode("ascii")
        routes = {
            "https://example.com": FakeHTTPResponse(
                b'<html><link rel="icon" href="data:image/png;base64,@@'
                + junk_b64.encode("ascii")
                + b'@@"></html>',
                "https://example.com/", "text/html",
            ),
            "https://example.com/favicon.ico": FakeHTTPResponse(
                self.ICO, "https://example.com/favicon.ico", "image/x-icon"
            ),
        }
        info = self._run("https://example.com", routes)
        self.assertTrue(info["icon_url"].endswith("/favicon.ico"))
        self.assertEqual(info["icon_hash"], fofatoto.favicon_hash(self.ICO))

    def test_html_parse_error_surfaced_in_final_error(self):
        class BoomParser(fofatoto._IconLinkParser):
            def feed(self, data):
                raise ValueError("boom at https://user:s3cret@cdn.example/private")

        page = "https://user:s3cret@example.com/private/page"
        favicon = "https://user:s3cret@example.com/favicon.ico"
        routes = {
            page: FakeHTTPResponse(b"<html>x</html>", page, "text/html"),
            favicon: urllib.error.HTTPError(favicon, 404, "Not Found", None, None),
        }
        stderr = io.StringIO()
        with mock.patch.object(fofatoto, "_IconLinkParser", BoomParser), mock.patch.object(sys, "stderr", stderr):
            with self.assertRaises(fofatoto.IconExtractError) as cm:
                self._run(page, routes)
        msg = str(cm.exception)
        self.assertEqual(msg, fofatoto._ICON_FETCH_FAIL)
        for leaked in ("boom", "s3cret", "private", "example.com", "favicon", "HTML 解析失败", "页面未找到"):
            self.assertNotIn(leaked, msg)
        log = stderr.getvalue()
        self.assertIn("(html-parse)", log)
        self.assertIn("https://example.com", log)
        for leaked in ("boom", "s3cret", "private", "favicon.ico"):
            self.assertNotIn(leaked, log)

    def test_missing_icon_error_hides_page_url(self):
        # 页面没有 icon，回退 /favicon.ico 也失败时，不回「页面未找到可用图标」和地址
        page = "https://user:s3cret@example.com/private/page"
        favicon = "https://user:s3cret@example.com/favicon.ico"
        routes = {
            page: FakeHTTPResponse(b"<html>no icon</html>", page, "text/html"),
            favicon: urllib.error.HTTPError(favicon, 404, "Not Found", None, None),
        }
        stderr = io.StringIO()
        with mock.patch.object(sys, "stderr", stderr):
            with self.assertRaises(fofatoto.IconExtractError) as cm:
                self._run(page, routes)
        msg = str(cm.exception)
        self.assertEqual(msg, fofatoto._ICON_FETCH_FAIL)
        for leaked in ("s3cret", "private", "example.com", "favicon", "页面未找到"):
            self.assertNotIn(leaked, msg)
        log = stderr.getvalue()
        self.assertIn("(http-status)", log)
        self.assertIn("https://example.com", log)
        self.assertNotIn("s3cret", log)
        self.assertNotIn("private", log)
        self.assertNotIn("favicon.ico", log)

    def test_empty_icon_response_rejected(self):
        # /favicon.ico 返回 200 空体时按失败处理，不产出空字节哈希，也不回地址
        page = "https://user:s3cret@example.com/private/page"
        favicon = "https://user:s3cret@example.com/favicon.ico"
        routes = {
            page: FakeHTTPResponse(b"<html>no icon</html>", page, "text/html"),
            favicon: FakeHTTPResponse(b"", favicon, "image/x-icon"),
        }
        stderr = io.StringIO()
        with mock.patch.object(sys, "stderr", stderr):
            with self.assertRaises(fofatoto.IconExtractError) as cm:
                self._run(page, routes)
        msg = str(cm.exception)
        self.assertEqual(msg, fofatoto._ICON_FETCH_FAIL)
        for leaked in ("s3cret", "private", "example.com", "favicon", "图标响应为空", "页面未找到"):
            self.assertNotIn(leaked, msg)
        log = stderr.getvalue()
        self.assertIn("(empty)", log)
        self.assertIn("https://example.com", log)
        self.assertNotIn("s3cret", log)
        self.assertNotIn("private", log)
        self.assertNotIn("favicon.ico", log)

    def test_timeout_error_classified(self):
        routes = {"https://slow.example": socket.timeout("timed out")}
        with self.assertRaises(fofatoto.IconExtractError) as cm:
            self._run("https://slow.example", routes)
        msg = str(cm.exception)
        self.assertEqual(msg, fofatoto._ICON_FETCH_FAIL)
        self.assertNotIn("slow.example", msg)
        self.assertNotIn("连接超时", msg)
        self.assertNotIn("timed out", msg)

    def test_http_status_error_classified(self):
        routes = {
            "https://example.com/secret": urllib.error.HTTPError(
                "https://example.com/secret", 503, "Service Unavailable", None, None
            )
        }
        with self.assertRaises(fofatoto.IconExtractError) as cm:
            self._run("https://example.com/secret", routes)
        msg = str(cm.exception)
        self.assertEqual(msg, fofatoto._ICON_FETCH_FAIL)
        self.assertNotIn("503", msg)
        self.assertNotIn("secret", msg)
        self.assertNotIn("example.com", msg)


class IconFetchGuardTest(unittest.TestCase):
    """图标抓取只连接全球 http(s)，失败文案不提供端口探测信息。"""

    PNG = b"\x89PNG\r\n\x1a\n" + b"rest-of-png"

    def test_address_policy_blocks_non_global(self):
        blocked = [
            "127.0.0.1",
            "10.1.2.3",
            "172.16.0.1",
            "192.168.1.1",
            "169.254.169.254",
            "0.0.0.0",
            "100.64.0.1",
            "224.0.0.1",
            "240.0.0.1",
            "255.255.255.255",
            "::1",
            "::",
            "fe80::1",
            "fc00::1",
            "fd00:ec2::254",
            "fec0::1",
            "::ffff:127.0.0.1",
            "::ffff:10.0.0.1",
            "::ffff:169.254.169.254",
            "::ffff:100.64.0.1",
            "2002:a9fe:a9fe::",
            "64:ff9b::169.254.169.254",
            "64:ff9b::8.8.8.8",
        ]
        allowed = ["8.8.8.8", "1.1.1.1", "93.184.216.34", "::ffff:8.8.8.8", "2606:4700:4700::1111"]
        for text in blocked:
            with self.subTest(blocked=text):
                self.assertTrue(fofatoto._icon_ip_blocked(ipaddress.ip_address(text)))
        for text in allowed:
            with self.subTest(allowed=text):
                self.assertFalse(fofatoto._icon_ip_blocked(ipaddress.ip_address(text)))

    def test_literal_non_global_hosts_never_connect(self):
        targets = [
            "http://127.0.0.1/",
            "http://127.0.0.1:22/",
            "http://10.1.2.3/secret",
            "http://192.168.1.1/",
            "http://172.16.5.5/",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]/",
            "http://[::ffff:169.254.169.254]/",
            "http://[fd00:ec2::254]/",
            "http://[fe80::1]/",
            "http://0.0.0.0/",
            "http://100.64.0.1/",
            "http://224.0.0.1/",
            "http://localhost/favicon.ico",
        ]

        def boom(*args, **kwargs):
            raise AssertionError("urlopen should not be called")

        with mock.patch.object(urllib.request, "urlopen", boom):
            for target in targets:
                with self.subTest(target=target):
                    with self.assertRaises(fofatoto.IconExtractError) as cm:
                        fofatoto.resolve_icon(target, allow_file=False)
                    msg = str(cm.exception)
                    self.assertEqual(msg, fofatoto._ICON_FETCH_FAIL)
                    self.assertNotIn("169.254", msg)
                    self.assertNotIn("meta-data", msg)
                    self.assertNotIn("secret", msg)
                    self.assertNotIn("连接超时", msg)
                    self.assertNotIn("连接失败", msg)

    def test_dns_to_private_or_metadata_rejected(self):
        calls = []

        def dns(host):
            if host == "metadata.google.internal":
                return ["169.254.169.254"]
            if host == "split.example":
                return ["8.8.8.8", "10.0.0.1"]
            return ["93.184.216.34"]

        for target in ("https://metadata.google.internal/computeMetadata/v1/", "https://split.example/a"):
            with self.subTest(target=target):
                calls.clear()
                with self.assertRaises(fofatoto.IconExtractError) as cm:
                    ResolveIconTest._run(target, {}, calls=calls, allow_file=False, dns=dns)
                self.assertEqual(calls, [])
                msg = str(cm.exception)
                self.assertEqual(msg, fofatoto._ICON_FETCH_FAIL)
                self.assertNotIn("metadata", msg)
                self.assertNotIn("169.254", msg)
                self.assertNotIn("10.0.0.1", msg)

    def test_redirect_to_private_and_non_http_rejected(self):
        cases = {
            "http://169.254.169.254/latest/meta-data/": "169.254.169.254",
            "ftp://127.0.0.1/secret.ico": "ftp",
            "file:///etc/passwd": "passwd",
        }
        for location, leaked in cases.items():
            with self.subTest(location=location):
                calls = []
                routes = {
                    "http://public.example/start": urllib.error.HTTPError(
                        "http://public.example/start",
                        302,
                        "Found",
                        {"Location": location},
                        None,
                    )
                }
                with self.assertRaises(fofatoto.IconExtractError) as cm:
                    ResolveIconTest._run(
                        "http://public.example/start",
                        routes,
                        calls=calls,
                        allow_file=False,
                        dns={
                            "public.example": "93.184.216.34",
                            "127.0.0.1": "127.0.0.1",
                            "169.254.169.254": "169.254.169.254",
                        },
                    )
                self.assertEqual(calls, ["http://public.example/start"])
                msg = str(cm.exception)
                self.assertEqual(msg, fofatoto._ICON_FETCH_FAIL)
                self.assertNotIn(leaked, msg)
                self.assertNotIn(location, msg)

    def test_response_redirect_to_private_rejected(self):
        calls = []
        routes = {
            "http://public.example/start": FakeHTTPResponse(
                b"",
                "http://public.example/start",
                status=302,
                headers={"Location": "http://10.2.3.4/hidden"},
            )
        }
        with self.assertRaises(fofatoto.IconExtractError) as cm:
            ResolveIconTest._run(
                "http://public.example/start",
                routes,
                calls=calls,
                allow_file=False,
                dns={"public.example": "93.184.216.34", "10.2.3.4": "10.2.3.4"},
            )
        self.assertEqual(calls, ["http://public.example/start"])
        self.assertEqual(str(cm.exception), fofatoto._ICON_FETCH_FAIL)
        self.assertNotIn("10.2.3.4", str(cm.exception))
        self.assertNotIn("hidden", str(cm.exception))

    def test_oversized_body_after_redirect_hides_final_url(self):
        # 2xx 超过大小上限时也走统一失败文案，不回显跳转后的路径和用户信息
        secret = "https://user:s3cret@cdn.example/private/icon.bin?token=abc"
        routes = {
            "http://public.example/start": FakeHTTPResponse(
                b"",
                "http://public.example/start",
                status=302,
                headers={"Location": secret},
            ),
            secret: FakeHTTPResponse(b"x" * 200, secret, "application/octet-stream"),
        }
        with mock.patch.object(fofatoto, "_MAX_ICON_BYTES", 100):
            with self.assertRaises(fofatoto.IconExtractError) as cm:
                ResolveIconTest._run(
                    "http://public.example/start",
                    routes,
                    allow_file=False,
                    dns={"public.example": "93.184.216.34", "cdn.example": "93.184.216.34"},
                )
        msg = str(cm.exception)
        self.assertEqual(msg, fofatoto._ICON_FETCH_FAIL)
        self.assertNotIn("cdn.example", msg)
        self.assertNotIn("private", msg)
        self.assertNotIn("s3cret", msg)
        self.assertNotIn("token", msg)
        self.assertNotIn("user:", msg)
        self.assertNotIn("超过大小上限", msg)

    def test_public_redirect_still_followed(self):
        calls = []
        routes = {
            "http://example.com/a": urllib.error.HTTPError(
                "http://example.com/a",
                302,
                "Found",
                {"Location": "https://cdn.example/icon.png"},
                None,
            ),
            "https://cdn.example/icon.png": FakeHTTPResponse(
                self.PNG, "https://cdn.example/icon.png", "image/png"
            ),
        }
        info = ResolveIconTest._run("http://example.com/a", routes, calls=calls, allow_file=False)
        self.assertEqual(info["icon_bytes"], self.PNG)
        self.assertEqual(info["icon_url"], "https://cdn.example/icon.png")
        self.assertEqual(calls, ["http://example.com/a", "https://cdn.example/icon.png"])

    def test_public_https_verifies_tls_and_fetches(self):
        seen = {}

        def fake_urlopen(req, timeout=None, context=None):
            seen["context"] = context
            seen["url"] = getattr(req, "full_url", req)
            return FakeHTTPResponse(self.PNG, seen["url"], "image/png")

        with (
            mock.patch.object(socket, "getaddrinfo", _fake_icon_getaddrinfo()),
            mock.patch.object(urllib.request, "urlopen", fake_urlopen),
        ):
            info = fofatoto.resolve_icon("https://example.com/logo.png", allow_file=False)
        self.assertEqual(info["icon_bytes"], self.PNG)
        self.assertEqual(info["icon_md5"], hashlib.md5(self.PNG).hexdigest())
        self.assertEqual(info["source"], "url")
        self.assertEqual(seen["url"], "https://example.com/logo.png")
        self.assertIsNotNone(seen["context"])
        self.assertEqual(seen["context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(seen["context"].check_hostname)
        ctx = fofatoto._icon_ssl_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_html_icon_link_to_loopback_is_not_fetched(self):
        calls = []
        routes = {
            "https://example.com": FakeHTTPResponse(
                b'<link rel="icon" href="http://127.0.0.1/secret.ico">',
                "https://example.com/",
                "text/html",
            ),
            "https://example.com/favicon.ico": FakeHTTPResponse(
                b"\x00\x00\x01\x00ico", "https://example.com/favicon.ico", "image/x-icon"
            ),
        }
        info = ResolveIconTest._run(
            "https://example.com",
            routes,
            calls=calls,
            allow_file=False,
            dns=lambda host: ["127.0.0.1"] if host == "127.0.0.1" else ["93.184.216.34"],
        )
        self.assertTrue(info["icon_url"].endswith("/favicon.ico"))
        self.assertNotIn("http://127.0.0.1/secret.ico", calls)
        self.assertNotIn("secret", info["icon_url"])

    def test_connect_failures_share_one_message(self):
        samples = [
            ("https://slow.example/a", socket.timeout("timed out")),
            ("https://down.example/a", urllib.error.URLError(ConnectionRefusedError(111, "refused"))),
            (
                "https://busy.example/secret",
                urllib.error.HTTPError("https://busy.example/secret", 503, "nope", None, None),
            ),
            (
                "https://nx.example/a",
                urllib.error.URLError(socket.gaierror(-2, "Name or service not known")),
            ),
        ]
        messages = []
        for url, exc in samples:
            with self.assertRaises(fofatoto.IconExtractError) as cm:
                ResolveIconTest._run(url, {url: exc}, allow_file=False)
            messages.append(str(cm.exception))
            self.assertNotIn("secret", str(cm.exception))
            self.assertNotIn(url, str(cm.exception))
        self.assertEqual(set(messages), {fofatoto._ICON_FETCH_FAIL})

    def test_unpatched_urlopen_pins_ip_and_ignores_proxy(self):
        seen = {}

        def fake_dns(host, port, *args, **kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 80))]

        def fake_cc(address, timeout=None, source_address=None):
            seen["address"] = address
            raise TimeoutError("stop")

        env = {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9"}
        with (
            mock.patch.dict(os.environ, env, clear=False),
            mock.patch.object(socket, "getaddrinfo", fake_dns),
            mock.patch.object(socket, "create_connection", fake_cc),
        ):
            with self.assertRaises(fofatoto.IconExtractError) as cm:
                fofatoto._fetch_url("http://example.com/favicon.ico", 1024)
        self.assertEqual(seen["address"], ("93.184.216.34", 80))
        self.assertEqual(str(cm.exception), fofatoto._ICON_FETCH_FAIL)
        self.assertNotIn("example.com", str(cm.exception))

    def test_https_pin_keeps_sni_and_verifies(self):
        conn = fofatoto._PinnedHTTPSConnection(
            "example.com",
            timeout=1,
            context=fofatoto._icon_ssl_context(),
            pinned_ip="93.184.216.34",
        )
        created = {}

        class Sock:
            def setsockopt(self, *args, **kwargs):
                return None

        def fake_cc(address, timeout=None, source_address=None):
            created["address"] = address
            return Sock()

        wrapped = {}

        def fake_wrap(sock, server_hostname=None):
            wrapped["sni"] = server_hostname
            return sock

        conn._create_connection = fake_cc
        conn._context.wrap_socket = fake_wrap
        conn.connect()
        self.assertEqual(created["address"], ("93.184.216.34", 443))
        self.assertEqual(wrapped["sni"], "example.com")
        self.assertEqual(conn._context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(conn._context.check_hostname)

    def test_getaddrinfo_failure_does_not_connect(self):
        calls = []

        def boom_dns(host, port, *args, **kwargs):
            raise socket.gaierror(8, "Name or service not known")

        def boom_open(*args, **kwargs):
            calls.append(args)
            raise AssertionError("urlopen should not be called")

        with (
            mock.patch.object(socket, "getaddrinfo", boom_dns),
            mock.patch.object(urllib.request, "urlopen", boom_open),
        ):
            with self.assertRaises(fofatoto.IconExtractError) as cm:
                fofatoto.resolve_icon("https://missing.example/a", allow_file=False)
        self.assertEqual(calls, [])
        self.assertEqual(str(cm.exception), fofatoto._ICON_FETCH_FAIL)
        self.assertNotIn("missing.example", str(cm.exception))

    def test_public_domain_and_proxy_policy_helpers(self):
        for ok in ("github.com", "www.baidu.com", "example.com.", "测试.中国", "a.b.co.uk"):
            with self.subTest(ok=ok):
                self.assertTrue(fofatoto._is_public_domain_name(ok))
        for bad in (
            "", "localhost", "sub.localhost", "metadata.google.internal", "printer.local",
            "router.home.arpa", "intranet", "127.0.0.1", "198.18.0.171", "198.18.1",
            "0177.0.0.1", "0x7f.0x0.0x0.0x1", "2130706433", "::1", "a..b.com",
        ):
            with self.subTest(bad=bad):
                self.assertFalse(fofatoto._is_public_domain_name(bad))
        self.assertTrue(fofatoto._is_loopback_host("127.0.0.1"))
        self.assertTrue(fofatoto._is_loopback_host("localhost"))
        self.assertTrue(fofatoto._is_loopback_host("::1"))
        self.assertFalse(fofatoto._is_loopback_host("0.0.0.0"))
        self.assertFalse(fofatoto._is_loopback_host("192.168.1.10"))
        policy = fofatoto._effective_icon_proxy_policy
        self.assertEqual(policy(None, "", local_only=True), (True, ""))
        self.assertEqual(policy(False, "http://127.0.0.1:7897", local_only=True), (False, ""))
        for mode in (True, False, None):
            for proxy in ("", "http://127.0.0.1:7897"):
                with self.subTest(mode=mode, proxy=proxy):
                    self.assertEqual(policy(mode, proxy, local_only=False), (False, ""))

    def test_allow_proxy_permits_domain_fake_ip_but_still_blocks_literal_and_private(self):
        # 公网形态域名解析到 Clash/Mihomo TUN Fake-IP (198.18.0.0/15 或 fdfe:dcba:9876::/48) 时，
        # allow_proxy=True 允许抓取；allow_proxy=False 严格拒绝；字面量 Fake-IP 和真实私网始终拒绝。
        for fake_ip in ("198.18.0.171", "fdfe:dcba:9876::1"):
            with self.subTest(fake_ip=fake_ip):
                dns = _fake_icon_getaddrinfo({"github.com": [fake_ip]})
                with (
                    mock.patch.object(socket, "getaddrinfo", dns),
                    mock.patch.object(urllib.request, "getproxies", return_value={}),
                ):
                    with self.assertRaises(fofatoto.IconExtractError):
                        fofatoto._check_icon_url("https://github.com/favicon.png", allow_proxy=False)
                    pinned, proxy_map = fofatoto._check_icon_url("https://github.com/favicon.png", allow_proxy=True)
                    self.assertEqual((pinned, proxy_map), (fake_ip, {}))

        # 字面量 Fake-IP / 变形数字 IP / 本地主机 / 解析到私网的域名即使 allow_proxy=True 也一律拒绝
        def tricky_dns(host, port, *args, **kwargs):
            mapping = {
                "198.18.1": ["198.18.0.1"],
                "localhost": ["127.0.0.1"],
                "metadata.google.internal": ["198.18.0.5"],
                "split.example": ["198.18.0.1", "10.0.0.1"],
                "evil.example": ["169.254.169.254"],
                "imds6.example": ["fd00:ec2::254"],
            }
            ips = mapping.get(host, ["127.0.0.1"])
            return [
                (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 80))
                for ip in ips
            ]

        with (
            mock.patch.object(socket, "getaddrinfo", tricky_dns),
            mock.patch.object(urllib.request, "getproxies", return_value={"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"}),
            mock.patch.object(urllib.request, "proxy_bypass", return_value=False),
        ):
            for blocked_url in (
                "http://198.18.0.171/",
                "http://[fdfe:dcba:9876::1]/",
                "http://198.18.1/",
                "http://127.0.0.1/",
                "http://169.254.169.254/latest/meta-data/",
                "http://localhost/",
                "https://metadata.google.internal/",
                "https://split.example/",
                "https://evil.example/",
                "https://imds6.example/",
            ):
                with self.subTest(blocked_url=blocked_url):
                    with self.assertRaises(fofatoto.IconExtractError) as cm:
                        fofatoto._check_icon_url(blocked_url, allow_proxy=True)
                    self.assertEqual(str(cm.exception), fofatoto._ICON_FETCH_FAIL)

    def test_allow_proxy_uses_http_proxy_filters_socks_and_blocks_private_redirects(self):
        fake_dns = _fake_icon_getaddrinfo({"github.com": ["198.18.0.171"]})
        with (
            mock.patch.object(socket, "getaddrinfo", fake_dns),
            mock.patch.object(urllib.request, "proxy_bypass", return_value=False),
            mock.patch.object(urllib.request, "getproxies", return_value={"https": "http://127.0.0.1:7897"}),
        ):
            pinned, proxy_map = fofatoto._check_icon_url("https://github.com/", allow_proxy=True)
            self.assertIsNone(pinned)
            self.assertEqual(proxy_map, {"https": "http://127.0.0.1:7897"})

        # socks5 代理不被 urllib HTTP opener 支持，应自动忽略并回退到 TUN Fake-IP 直连
        with (
            mock.patch.object(socket, "getaddrinfo", fake_dns),
            mock.patch.object(urllib.request, "proxy_bypass", return_value=False),
            mock.patch.object(urllib.request, "getproxies", return_value={"https": "socks5://127.0.0.1:7890"}),
        ):
            pinned, proxy_map = fofatoto._check_icon_url("https://github.com/", allow_proxy=True)
            self.assertEqual(pinned, "198.18.0.171")
            self.assertEqual(proxy_map, {})

        # proxy_bypass 命中时不走代理
        with (
            mock.patch.object(socket, "getaddrinfo", fake_dns),
            mock.patch.object(urllib.request, "proxy_bypass", return_value=True),
            mock.patch.object(urllib.request, "getproxies", return_value={"https": "http://127.0.0.1:7897"}),
        ):
            pinned, proxy_map = fofatoto._check_icon_url("https://github.com/", allow_proxy=True)
            self.assertEqual(pinned, "198.18.0.171")
            self.assertEqual(proxy_map, {})

        # 本机无直连 DNS 时，公网形态域名在存在有效 HTTP 代理时交由代理解析，本地后缀仍失败
        with (
            mock.patch.object(socket, "getaddrinfo", side_effect=socket.gaierror(8, "no dns")),
            mock.patch.object(urllib.request, "proxy_bypass", return_value=False),
            mock.patch.object(urllib.request, "getproxies", return_value={"https": "http://127.0.0.1:7897"}),
        ):
            pinned, proxy_map = fofatoto._check_icon_url("https://github.com/", allow_proxy=True)
            self.assertEqual((pinned, proxy_map), (None, {"https": "http://127.0.0.1:7897"}))
            with self.assertRaises(fofatoto.IconExtractError):
                fofatoto._check_icon_url("https://metadata.google.internal/", allow_proxy=True)

        # allow_proxy=True 时经代理的重定向落到内网或字面量 Fake-IP 依然被拦截
        proxied_calls = []

        def fake_proxied(req, timeout, context, proxy_map):
            proxied_calls.append((req.full_url, proxy_map, context.verify_mode, context.check_hostname))
            return FakeHTTPResponse(
                b"", req.full_url, status=302, headers={"Location": "http://198.18.0.1/secret.ico"}
            )

        with (
            mock.patch.object(socket, "getaddrinfo", fake_dns),
            mock.patch.object(urllib.request, "proxy_bypass", return_value=False),
            mock.patch.object(urllib.request, "getproxies", return_value={"https": "http://127.0.0.1:7897"}),
            mock.patch.object(fofatoto, "_open_proxied_icon_request", side_effect=fake_proxied),
        ):
            with self.assertRaises(fofatoto.IconExtractError) as cm:
                fofatoto._fetch_url("https://github.com/", 1024, allow_proxy=True)
        self.assertEqual(str(cm.exception), fofatoto._ICON_FETCH_FAIL)
        self.assertEqual(len(proxied_calls), 1)
        self.assertEqual(proxied_calls[0][1], {"https": "http://127.0.0.1:7897"})
        self.assertEqual(proxied_calls[0][2], ssl.CERT_REQUIRED)
        self.assertTrue(proxied_calls[0][3])


class IconCacheTest(unittest.TestCase):
    """resolve_icon_cached 不缓存原始 icon_bytes（PR #2 复核意见）"""

    def test_cache_strips_bytes_and_reuses_entry(self):
        png = b"\x89PNG\r\n\x1a\n" + b"payload"
        calls = []

        def fake_urlopen(req, timeout=None, context=None):
            calls.append(getattr(req, "full_url", req))
            return FakeHTTPResponse(png, "https://example.com/f.png", "image/png")

        with mock.patch.object(fofatoto, "_icon_cache", fofatoto._IconCache()):
            with (
                mock.patch.object(socket, "getaddrinfo", _fake_icon_getaddrinfo()),
                mock.patch.object(urllib.request, "urlopen", fake_urlopen),
            ):
                info = fofatoto.resolve_icon_cached("https://example.com/f.png")
                again = fofatoto.resolve_icon_cached("https://example.com/f.png")
        self.assertNotIn("icon_bytes", info)
        self.assertEqual(info["icon_hash"], fofatoto.favicon_hash(png))
        self.assertEqual(again["icon_hash"], info["icon_hash"])
        self.assertEqual(len(calls), 1)

    def test_cache_evicts_oldest_at_max(self):
        cache = fofatoto._IconCache(capacity=2)
        with mock.patch.object(fofatoto, "resolve_icon", return_value={}) as resolve:
            for target in ("a", "b", "a", "c", "b"):
                cache.resolve(target)
            self.assertEqual([call.args[0] for call in resolve.call_args_list], ["a", "b", "c"])
            cache.resolve("a")
            self.assertEqual(resolve.call_count, 4)

    def test_cache_separates_proxy_settings_and_copies_results(self):
        cache = fofatoto._IconCache()
        with mock.patch.object(fofatoto, "resolve_icon", return_value={"icon_hash": 7}) as resolve:
            cache.resolve(" a ")["icon_hash"] = 0
            self.assertEqual(cache.resolve("a")["icon_hash"], 7)
            cache.resolve("a", allow_proxy=True)
            cache.resolve("a", allow_proxy=True, proxy_url="http://proxy.test")
            self.assertEqual(resolve.call_count, 3)
            self.assertTrue(all(call.kwargs["allow_file"] is False for call in resolve.call_args_list))

    def test_concurrent_same_target_does_not_evict_another_entry(self):
        cache = fofatoto._IconCache(capacity=2)
        barrier = threading.Barrier(2, timeout=5)

        def resolve(target, **kwargs):
            if target == "b":
                barrier.wait()
            return {"icon_hash": target}

        with mock.patch.object(fofatoto, "resolve_icon", side_effect=resolve) as fetch:
            cache.resolve("a")
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(list(pool.map(cache.resolve, ["b", "b"])), [{"icon_hash": "b"}] * 2)
            cache.resolve("a")
            self.assertEqual(fetch.call_count, 3)

    def test_failed_resolution_not_cached(self):
        # 瞬时失败不进缓存：下一条请求应重试而不是永久命中错误
        png = b"\x89PNG\r\n\x1a\n" + b"payload"
        state = {"fail": True}

        def fake_urlopen(req, timeout=None, context=None):
            if state["fail"]:
                raise urllib.error.URLError("transient outage")
            return FakeHTTPResponse(png, "https://y.test/f.png", "image/png")

        with mock.patch.object(fofatoto, "_icon_cache", fofatoto._IconCache()):
            with (
                mock.patch.object(socket, "getaddrinfo", _fake_icon_getaddrinfo()),
                mock.patch.object(urllib.request, "urlopen", fake_urlopen),
            ):
                with self.assertRaises(fofatoto.IconExtractError):
                    fofatoto.resolve_icon_cached("y.test")
                state["fail"] = False
                info = fofatoto.resolve_icon_cached("y.test")
                self.assertEqual(info["icon_hash"], fofatoto.favicon_hash(png))
                with mock.patch.object(fofatoto, "resolve_icon") as resolve:
                    self.assertEqual(fofatoto.resolve_icon_cached("y.test"), info)
                    resolve.assert_not_called()


class ApiIconEndpointTest(unittest.TestCase):
    """_handle_icon 端点契约（__new__ + mock 响应通道，不起真实服务）"""

    @staticmethod
    def _handler(body):
        handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
        sent = {}
        handler._read_body = mock.Mock(return_value=body)
        handler._send_json = mock.Mock(
            side_effect=lambda data, status=200: sent.update(json=data, status=status)
        )
        handler._send_error = mock.Mock(
            side_effect=lambda error, status=200, data=None: sent.update(error=error, status=status)
        )
        return handler, sent

    def test_missing_target_rejected(self):
        handler, sent = self._handler({})
        handler._handle_icon()
        handler._send_json.assert_not_called()
        self.assertEqual(sent["error"], "Target is required")

    def test_success_payload_contract(self):
        # 前端只读 data.icon_hash，字段缺失会被填成 icon_hash="undefined"，端点必须保证存在
        handler, sent = self._handler({"target": "https://example.com"})
        info = {
            "icon_hash": "-123",
            "icon_md5": "ab",
            "icon_url": "https://example.com/f.png",
            "icon_size": 5,
            "source": "url",
        }
        with mock.patch.object(fofatoto, "resolve_icon_cached", return_value=info):
            handler._handle_icon()
        handler._send_error.assert_not_called()
        self.assertTrue(sent["json"]["success"])
        for key in ("icon_hash", "icon_md5", "icon_url", "icon_size", "source"):
            self.assertIn(key, sent["json"]["data"])
        self.assertEqual(sent["json"]["data"]["icon_hash"], "-123")

    def test_extract_error_maps_to_error_response(self):
        handler, sent = self._handler({"target": "does-not-exist.example"})
        with mock.patch.object(
            fofatoto, "resolve_icon_cached", side_effect=fofatoto.IconExtractError(fofatoto._ICON_FETCH_FAIL)
        ):
            handler._handle_icon()
        handler._send_json.assert_not_called()
        self.assertEqual(str(sent["error"]), fofatoto._ICON_FETCH_FAIL)

    def test_unexpected_exception_still_answers(self):
        handler, sent = self._handler({"target": "https://example.com"})
        with mock.patch.object(fofatoto, "resolve_icon_cached", side_effect=RuntimeError("boom")):
            handler._handle_icon()
        handler._send_json.assert_not_called()
        self.assertIn("boom", str(sent["error"]))

    def test_local_file_path_never_resolved_as_file(self):
        # 端点级不变量：Web 端 allow_file 硬编码 False，本地路径不得被读取后返回
        with tempfile.NamedTemporaryFile(suffix=".ico", delete=False) as fh:
            fh.write(b"\x00\x00\x01\x00local-secret")
            path = fh.name
        try:
            handler, sent = self._handler({"target": path})

            def fake_urlopen(req, timeout=None, context=None):
                raise urllib.error.URLError("network disabled")

            with (
                mock.patch.object(socket, "getaddrinfo", _fake_icon_getaddrinfo()),
                mock.patch.object(urllib.request, "urlopen", fake_urlopen),
            ):
                handler._handle_icon()
            handler._send_json.assert_not_called()
            self.assertIsInstance(sent["error"], fofatoto.IconExtractError)
            self.assertEqual(str(sent["error"]), fofatoto._ICON_FETCH_FAIL)
            self.assertNotIn(path, str(sent["error"]))
            self.assertNotIn("local-secret", str(sent["error"]))
        finally:
            os.unlink(path)

    def test_metadata_target_error_hides_url_and_cause(self):
        handler, sent = self._handler({"target": "http://169.254.169.254/latest/meta-data/"})

        def boom(*args, **kwargs):
            raise AssertionError("urlopen should not be called")

        with mock.patch.object(fofatoto, "_icon_cache", fofatoto._IconCache()):
            with mock.patch.object(urllib.request, "urlopen", boom):
                handler._handle_icon()
        handler._send_json.assert_not_called()
        self.assertEqual(str(sent["error"]), fofatoto._ICON_FETCH_FAIL)
        self.assertNotIn("169.254", str(sent["error"]))
        self.assertNotIn("meta-data", str(sent["error"]))
        self.assertNotIn("超时", str(sent["error"]))

    def test_icon_proxy_policy_depends_on_listen_host_and_config_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.toml"
            cfg.write_text(
                '[[accounts]]\nurl = "https://fofa.info"\nkey = "icon-policy-test-key"\n',
                encoding="utf-8",
            )
            cm = fofatoto.ConfigManager(cfg)

            def make_handler(host):
                handler, _ = self._handler({"target": "https://github.com"})
                handler.config_manager = cm
                handler._request_config = None
                handler.server = mock.Mock(server_address=(host, 17380))
                return handler

            # 回环监听默认启用代理/Fake-IP 兼容；非回环监听（0.0.0.0 / 局域网 IP）默认关闭
            self.assertEqual(make_handler("127.0.0.1")._icon_proxy_policy(), (True, ""))
            self.assertEqual(make_handler("::1")._icon_proxy_policy(), (True, ""))
            self.assertEqual(make_handler("0.0.0.0")._icon_proxy_policy(), (False, ""))
            self.assertEqual(make_handler("192.168.1.20")._icon_proxy_policy(), (False, ""))

            # 非回环监听未开启 web_auth 时禁止通过 [icon] 启用代理（防裂脑/DNS重绑定 SSRF）
            cfg.write_text(
                '[[accounts]]\nurl = "https://fofa.info"\nkey = "icon-policy-test-key"\n'
                '[icon]\nuse_proxy = true\nproxy = "http://127.0.0.1:7897"\n',
                encoding="utf-8",
            )
            self.assertEqual(make_handler("0.0.0.0")._icon_proxy_policy(), (False, ""))
            self.assertEqual(
                make_handler("127.0.0.1")._icon_proxy_policy(),
                (True, "http://127.0.0.1:7897"),
            )

            # 登录不改变网络边界，必须按实际绑定地址判断。
            cfg.write_text(
                '[[accounts]]\nurl = "https://fofa.info"\nkey = "icon-policy-test-key"\n'
                '[web_auth]\nenabled = true\nsecret = "icon-proxy-auth-secret"\n'
                '[icon]\nuse_proxy = true\nproxy = "http://127.0.0.1:7897"\n',
                encoding="utf-8",
            )
            for host in ("0.0.0.0", "192.168.1.20", "::"):
                handler = make_handler(host)
                handler.listen_host = "localhost"
                self.assertEqual(handler._icon_proxy_policy(), (False, ""))
            self.assertEqual(make_handler("127.0.0.1")._icon_proxy_policy(), (True, "http://127.0.0.1:7897"))

            # 显式关闭即使在回环监听下也禁用代理
            cfg.write_text(
                '[[accounts]]\nurl = "https://fofa.info"\nkey = "icon-policy-test-key"\n'
                '[icon]\nuse_proxy = false\nproxy = "http://127.0.0.1:7897"\n',
                encoding="utf-8",
            )
            self.assertEqual(make_handler("127.0.0.1")._icon_proxy_policy(), (False, ""))

            # 无效 [icon] 配置 fail-closed 回退关闭（不启用代理也不回退系统代理），同时保留有效账号
            fail_closed_cases = (
                ('', '[icon]\nuse_proxy = "yes"\nproxy = "socks5://127.0.0.1:7890"\n', ("icon.use_proxy", "icon.proxy")),
                ('', '[icon]\nuse_proxy = "false"\nproxy = "http://127.0.0.1:7897"\n', ("icon.use_proxy",)),
                ('', '[icon]\nuse_proxy = true\nproxy = "http://127.0.0.1:0"\n', ("icon.proxy",)),
                ('', '[icon]\nuse_proxy = true\nproxy = "http://127.0.0.1:7897/path"\n', ("icon.proxy",)),
                ('', '[icon]\nuse_proxy = true\nproxy = "http://127.0.0.1:7897?a=1"\n', ("icon.proxy",)),
                ('', '[icon]\nuse_proxy = true\nproxy = "http://127.0.0.1:7897\\r\\n"\n', ("icon.proxy",)),
                ('', '[icon]\nuse_proxy = true\nproxy = "http://127.0.0.1: 7897"\n', ("icon.proxy",)),
                ('icon = "bad"\n', '', ("icon 需要是配置表",)),
            )
            for top_snippet, tail_snippet, expected_issues in fail_closed_cases:
                with self.subTest(snippet=top_snippet + tail_snippet):
                    cfg.write_text(
                        top_snippet
                        + '[[accounts]]\nurl = "https://fofa.info"\nkey = "icon-policy-test-key"\n'
                        '[web_auth]\nenabled = true\nsecret = "icon-proxy-auth-secret"\n'
                        + tail_snippet,
                        encoding="utf-8",
                    )
                    snap = cm.snapshot(force=True)
                    self.assertTrue(bool(snap.accounts))
                    self.assertEqual(snap.icon_settings(), (False, ""))
                    self.assertEqual(make_handler("0.0.0.0")._icon_proxy_policy(), (False, ""))
                    self.assertEqual(make_handler("127.0.0.1")._icon_proxy_policy(), (False, ""))
                    for needle in expected_issues:
                        self.assertTrue(any(needle in issue for issue in snap.issues), snap.issues)

            # _icon_http_proxies 同样拒绝畸形环境变量代理
            for bad_env_proxy in (
                "http://127.0.0.1:0",
                "http://127.0.0.1:7897/path",
                "http://127.0.0.1:7897?k=v",
                "http://127.0.0.1:7897\r\nHost: evil",
            ):
                with (
                    self.subTest(bad_env_proxy=bad_env_proxy),
                    mock.patch.object(urllib.request, "proxy_bypass", return_value=False),
                    mock.patch.object(urllib.request, "getproxies", return_value={"https": bad_env_proxy}),
                ):
                    self.assertEqual(fofatoto._icon_http_proxies("https://github.com/"), {})


class MainIconModeTest(unittest.TestCase):
    """--icon 与 -w/-b 互斥、以及 --icon 不落入 Web 模式"""

    def test_icon_conflicts_with_web_and_batch(self):
        # 缺密钥或缺批量文件也会 sys.exit(1)；必须看到互斥文案，两条臂才算守住。
        self.enterContext(mock.patch.object(fofatoto, "_update_checker", fofatoto._UpdateChecker()))
        for extra in (["-w"], ["-b", "targets.txt"]):
            with self.subTest(extra=extra):
                stderr = io.StringIO()
                argv = ["fofatoto.py", "--no-update-check", "--icon", "example.com", *extra]
                with (
                    mock.patch.object(sys, "argv", argv),
                    mock.patch.object(sys, "stderr", stderr),
                    mock.patch.object(fofatoto, "announce_update"),
                ):
                    with self.assertRaises(SystemExit) as cm:
                        fofatoto.main()
                self.assertEqual(cm.exception.code, 1)
                self.assertIn("不能同时使用", stderr.getvalue())

    def test_icon_mode_without_query_runs_icon_not_web(self):
        # 回归敏感行：web_mode 条件若丢掉 `and not args.icon`，--icon 会静默拉起 Web UI
        with (
            mock.patch.object(sys, "argv", ["fofatoto.py", "--icon", "example.com"]),
            mock.patch.object(fofatoto, "ConfigManager") as cm_cls,
            mock.patch.object(fofatoto, "print_account_status"),
            mock.patch.object(fofatoto, "handle_icon_mode") as him,
            mock.patch.object(fofatoto, "FofaWebServer") as server,
            mock.patch.object(fofatoto, "announce_update"),
        ):
            cm_cls.return_value.ensure_exists.return_value = True
            cm_cls.return_value.is_valid.return_value = True
            fofatoto.main()
        him.assert_called_once()
        server.assert_not_called()


class _ReleaseResponse:
    def __init__(self, body: bytes):
        self._body = body
        self._pos = 0
        self.status = 200

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            n = len(self._body) - self._pos
        chunk = self._body[self._pos : self._pos + n]
        self._pos += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class UpdateCheckTest(unittest.TestCase):
    """GitHub Releases 版本检查：比较、缓存、失败静默、Web 载荷。不发真实请求。"""

    def setUp(self):
        self.enterContext(mock.patch.dict(os.environ, {"FOFATOTO_NO_UPDATE_CHECK": ""}))
        self._tmpdir = tempfile.TemporaryDirectory()
        self.cache_path = Path(self._tmpdir.name) / "update.json"
        self._cache_patch = mock.patch.object(
            fofatoto, "_update_cache_file", return_value=self.cache_path
        )
        self.addCleanup(self._tmpdir.cleanup)
        self.enterContext(self._cache_patch)
        self.checker = fofatoto._UpdateChecker()
        self.enterContext(mock.patch.object(fofatoto, "_update_checker", self.checker))
        self.addCleanup(self._wait_for_check)

    def _wait_for_check(self):
        with self.checker._lock:
            thread = self.checker._thread
        if thread is not None:
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())

    def test_background_check_shares_announcement_but_not_suppression_between_instances(self):
        with (
            mock.patch.object(threading.Thread, "start", autospec=True) as start,
            mock.patch.object(fofatoto, "fetch_latest_release", return_value=None) as fetch,
            mock.patch.object(fofatoto, "_print_update_notice") as notice,
        ):
            self.assertTrue(self.checker.snapshot()["pending"])
            self.checker.announce(blocking=False)
            start.assert_called_once()
            start.call_args.args[0].run()
            fetch.assert_called_once()
            notice.assert_called_once()
            self.checker.suppress()
            self.assertTrue(self.checker.disabled())
            self.assertFalse(fofatoto._UpdateChecker().disabled())

    def test_slow_disk_read_does_not_replace_completed_update(self):
        def read_while_check_finishes(now):
            self.checker._fetch_and_store()
            return fofatoto.UpdateStatus(current=fofatoto.APP_VERSION, checked_at=now, ok=False)

        with (
            mock.patch.object(fofatoto, "_read_disk_cache", side_effect=read_while_check_finishes),
            mock.patch.object(fofatoto, "fetch_latest_release", return_value=("9.0.0", "mock")) as fetch,
        ):
            self.assertEqual(self.checker.snapshot()["latest"], "9.0.0")
            self.assertEqual(self.checker.snapshot()["latest"], "9.0.0")
            fetch.assert_called_once()

    def test_parse_and_compare_versions(self):
        self.assertEqual(fofatoto.parse_version("v1.2.3"), (1, 2, 3))
        self.assertIsNone(fofatoto.parse_version("v" + "9" * 6000))
        self.assertEqual(fofatoto.parse_version("1.2"), (1, 2))
        self.assertIsNone(fofatoto.parse_version("1.2.3-beta"))
        self.assertIsNone(fofatoto.parse_version("v1.2.3-rc1"))
        self.assertIsNone(fofatoto.parse_version(""))
        self.assertTrue(fofatoto.is_newer_version("1.10.0", "1.9.0"))
        self.assertTrue(fofatoto.is_newer_version("v1.8.0", "1.7.0"))
        self.assertFalse(fofatoto.is_newer_version("1.7", "1.7.0"))
        self.assertFalse(fofatoto.is_newer_version("1.6.9", "1.7.0"))
        self.assertFalse(fofatoto.is_newer_version("nope", "1.7.0"))

    def test_fetch_parses_release(self):
        body = json.dumps(
            {
                "tag_name": "v9.1.0",
                "html_url": "https://github.com/keyblues/fofatoto/releases/tag/v9.1.0",
                "draft": False,
                "prerelease": False,
            }
        ).encode()
        seen = {}

        def fake(req, timeout=None):
            seen["url"] = req.full_url
            seen["timeout"] = timeout
            seen["ua"] = req.get_header("User-agent")
            return _ReleaseResponse(body)

        with mock.patch.object(urllib.request, "urlopen", fake):
            found = fofatoto.fetch_latest_release(2.5)
        self.assertEqual(
            found,
            ("9.1.0", "https://github.com/keyblues/fofatoto/releases/tag/v9.1.0"),
        )
        self.assertIn("/repos/keyblues/fofatoto/releases/latest", seen["url"])
        self.assertEqual(seen["timeout"], 2.5)
        self.assertIn(f"fofatoto/{fofatoto.APP_VERSION}", seen["ua"])

    def test_fetch_rejects_prerelease_draft_and_bad_payloads(self):
        def respond(payload):
            def fake(req, timeout=None):
                return _ReleaseResponse(json.dumps(payload).encode())

            with mock.patch.object(urllib.request, "urlopen", fake):
                return fofatoto.fetch_latest_release()

        self.assertIsNone(respond({"tag_name": "v9.0.0", "prerelease": True}))
        self.assertIsNone(respond({"tag_name": "v9.0.0", "draft": True}))
        self.assertIsNone(respond({"tag_name": "nightly"}))
        self.assertIsNone(respond([]))

    def test_fetch_swallows_network_errors_and_oversized_body(self):
        def boom(req, timeout=None):
            raise urllib.error.URLError("offline")

        with mock.patch.object(urllib.request, "urlopen", boom):
            self.assertIsNone(fofatoto.fetch_latest_release())

        huge = b"{" + b"x" * (fofatoto.UPDATE_RESPONSE_LIMIT + 1)

        def oversized(req, timeout=None):
            return _ReleaseResponse(huge)

        with mock.patch.object(urllib.request, "urlopen", oversized):
            self.assertIsNone(fofatoto.fetch_latest_release())

    def test_untrusted_release_url_is_replaced(self):
        body = json.dumps(
            {
                "tag_name": "v9.1.0",
                "html_url": "https://evil.example/phish",
            }
        ).encode()

        def fake(req, timeout=None):
            return _ReleaseResponse(body)

        with mock.patch.object(urllib.request, "urlopen", fake):
            found = fofatoto.fetch_latest_release()
        self.assertEqual(
            found[1], "https://github.com/keyblues/fofatoto/releases/tag/v9.1.0"
        )

    def test_announce_prints_newer_version_and_uses_cache(self):
        url = "https://github.com/keyblues/fofatoto/releases/tag/v9.2.0"
        calls = {"n": 0}

        def fake(timeout=None):
            calls["n"] += 1
            return ("9.2.0", url)

        buf = io.StringIO()
        with mock.patch.object(fofatoto, "fetch_latest_release", fake):
            with mock.patch("sys.stdout", buf):
                fofatoto.announce_update(blocking=True)
                fofatoto.announce_update(blocking=True)
        text = buf.getvalue()
        self.assertIn("发现新版本 v9.2.0", text)
        self.assertIn(f"当前 v{fofatoto.APP_VERSION}", text)
        self.assertIn(url, text)
        self.assertEqual(calls["n"], 1)
        cached = json.loads(self.cache_path.read_text(encoding="utf-8"))
        self.assertEqual(cached["latest"], "9.2.0")
        self.assertTrue(cached["ok"])

    def test_current_version_is_silent(self):
        def fake(timeout=None):
            return (
                fofatoto.APP_VERSION,
                f"https://github.com/keyblues/fofatoto/releases/tag/v{fofatoto.APP_VERSION}",
            )

        buf = io.StringIO()
        with mock.patch.object(fofatoto, "fetch_latest_release", fake):
            with mock.patch("sys.stdout", buf):
                fofatoto.announce_update(blocking=True)
        self.assertNotIn("发现新版本", buf.getvalue())
        snap = fofatoto.snapshot_update()
        self.assertFalse(snap["update_available"])
        self.assertFalse(snap["pending"])

    def test_failure_is_cached_until_fail_ttl(self):
        clock = {"t": 1_700_000_000.0}
        calls = {"n": 0}

        def now():
            return clock["t"]

        def fake(timeout=None):
            calls["n"] += 1
            return None

        with (
            mock.patch.object(fofatoto.time, "time", now),
            mock.patch.object(fofatoto, "fetch_latest_release", fake),
        ):
            fofatoto.announce_update(blocking=True)
            fofatoto.announce_update(blocking=True)
            self.assertEqual(calls["n"], 1)
            clock["t"] += fofatoto.UPDATE_FAIL_TTL + 1
            fofatoto.announce_update(blocking=True)
            self.assertEqual(calls["n"], 2)

    def test_disk_cache_rewrites_untrusted_url(self):
        self.cache_path.write_text(
            json.dumps(
                {
                    "checked_at": time.time(),
                    "ok": True,
                    "latest": "9.9.0",
                    "url": "https://evil.example/phish",
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.object(fofatoto, "fetch_latest_release") as fetch:
            snap = fofatoto.snapshot_update()
        fetch.assert_not_called()
        self.assertTrue(snap["update_available"])
        self.assertEqual(snap["latest"], "9.9.0")
        self.assertEqual(
            snap["url"], "https://github.com/keyblues/fofatoto/releases/tag/v9.9.0"
        )
        self.assertFalse(snap["pending"])

    def test_disabled_by_env_and_flag(self):
        with mock.patch.object(fofatoto, "fetch_latest_release") as fetch:
            with mock.patch.dict(os.environ, {"FOFATOTO_NO_UPDATE_CHECK": "1"}):
                fofatoto.announce_update(blocking=True)
                snap = fofatoto.snapshot_update()
            fetch.assert_not_called()
        self.assertFalse(snap["update_available"])
        self.assertFalse(snap["pending"])

        fofatoto.suppress_update_check()
        with mock.patch.object(fofatoto, "fetch_latest_release") as fetch:
            fofatoto.announce_update(blocking=True)
            fetch.assert_not_called()
        self.assertTrue(fofatoto.update_check_disabled())
        args = fofatoto.build_parser().parse_args(["--no-update-check"])
        self.assertTrue(args.no_update_check)

    def test_failed_worker_start_allows_another_update_attempt(self):
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("no thread")):
            fofatoto.announce_update(blocking=False)
            self.assertFalse(fofatoto.snapshot_update()["pending"])
        self.assertFalse(self.checker._thread)
        self.assertFalse(self.checker._announce)
        with (
            mock.patch.object(threading.Thread, "start", autospec=True, side_effect=lambda thread: thread.run()),
            mock.patch.object(fofatoto, "fetch_latest_release", return_value=None) as fetch,
        ):
            fofatoto.snapshot_update()
            fetch.assert_called_once()
            self.assertFalse(fofatoto.snapshot_update()["pending"])

    def test_invalid_timestamp_cannot_hide_updates(self):
        for timestamp in (float("nan"), float("inf"), 10 ** 500):
            with self.subTest(timestamp=timestamp):
                self.assertIsNone(fofatoto._status_from_mapping(
                    {"ok": True, "checked_at": timestamp, "latest": "1.0.0"}, time.time()
                ))

    def test_snapshot_pending_then_ready(self):
        started = threading.Event()
        release = threading.Event()
        url = "https://github.com/keyblues/fofatoto/releases/tag/v9.0.0"

        def fake(timeout=None):
            started.set()
            self.assertTrue(release.wait(2))
            return ("9.0.0", url)

        with mock.patch.object(fofatoto, "fetch_latest_release", fake):
            first = fofatoto.snapshot_update()
            self.assertTrue(first["pending"])
            self.assertFalse(first["update_available"])
            self.assertTrue(started.wait(1))
            release.set()
            snap = first
            deadline = time.time() + 2
            while time.time() < deadline:
                snap = fofatoto.snapshot_update()
                if not snap["pending"]:
                    break
                time.sleep(0.01)
        self.assertFalse(snap["pending"])
        self.assertTrue(snap["update_available"])
        self.assertEqual(snap["latest"], "9.0.0")
        self.assertEqual(snap["url"], url)

    def test_update_endpoint_and_route(self):
        handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
        sent = {}
        handler._send_json = lambda data, status=200: sent.update(json=data, status=status)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "config.json"
        path.write_text('{"url":"https://fofa.info","key":"update-test-key"}', encoding="utf-8")
        handler.config_manager = fofatoto.ConfigManager(path)
        payload = {
            "current": fofatoto.APP_VERSION,
            "latest": "9.0.0",
            "update_available": True,
            "url": "https://github.com/keyblues/fofatoto/releases/tag/v9.0.0",
            "pending": False,
        }
        with mock.patch.object(fofatoto, "snapshot_update", return_value=payload):
            handler._handle_update()
        self.assertTrue(sent["json"]["success"])
        self.assertEqual(sent["json"]["data"]["latest"], "9.0.0")

        handler.path = "/api/update"
        handler._handle_update = mock.Mock()
        handler.do_GET()
        handler._handle_update.assert_called_once()

    def test_web_template_has_update_badge(self):
        html = fofatoto.render_web_html()
        self.assertIn('id="updateBadge"', html)
        self.assertIn('fetch("/api/update")', html)
        self.assertIn(f"{fofatoto.GITHUB_URL}/releases/", html)
        self.assertNotIn("__GITHUB_URL__", html)

    def test_no_update_check_flag_suppresses_before_web(self):
        # 抑制标志必须在 FofaWebServer.start 被调用时已经置位。Web 模式的
        # main() 不调用 announce_update，mock 掉服务器后看不到这次检查。
        seen = {}

        def on_start():
            seen["forced_off"] = fofatoto.update_check_disabled()

        with (
            mock.patch.dict(os.environ, {"FOFATOTO_NO_UPDATE_CHECK": ""}),
            mock.patch.object(sys, "argv", ["fofatoto.py", "--no-update-check"]),
            mock.patch.object(fofatoto, "ConfigManager") as cm_cls,
            mock.patch.object(fofatoto, "FofaWebServer") as server,
            mock.patch.object(fofatoto, "fetch_latest_release"),
        ):
            cm_cls.return_value.ensure_exists.return_value = True
            cm_cls.return_value.is_valid.return_value = False
            server.return_value.start.side_effect = on_start
            fofatoto.main()
        server.return_value.start.assert_called_once()
        self.assertIs(seen["forced_off"], True)


def _plain_log(text: str) -> str:
    return re.sub(r"\033\[[0-9;]*m", "", text)


class WebAccessLogTest(unittest.TestCase):
    """Web UI 启动后的 CLI 访问日志：轮询与浏览器探测静默，操作与错误保留。"""

    def setUp(self):
        self.log = self.enterContext(mock.patch.object(fofatoto, "_web_log", fofatoto._WebAccessLog()))

    def _handler(self, method, path, peer="127.0.0.1"):
        handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
        handler.command = method
        handler.path = path
        handler.client_address = (peer, 12345)
        return handler

    def _logged(self, handler, code=200, error=None):
        buf = io.StringIO()
        with mock.patch.object(sys, "stderr", buf):
            if error is None:
                handler.log_request(code)
            else:
                handler.log_error(*error)
        return _plain_log(buf.getvalue())

    def _at(self, method, target, code, peer="", clock="14:48:02"):
        return _plain_log(fofatoto._format_web_access(method, target, code, peer, clock))

    def test_independent_log_instances_keep_separate_homepage_windows(self):
        other = fofatoto._WebAccessLog()
        with mock.patch.object(sys, "stderr", io.StringIO()) as output:
            for log in (self.log, self.log, other):
                log.request("GET", "/?secret=private", 200, ("127.0.0.1", 12345))
            self.assertEqual(output.getvalue().count("[web]"), 2)
            self.assertNotIn("private", output.getvalue())

    def test_access_line_aligns_method_path_and_status(self):
        search = self._at("GET", "/api/search", 200)
        home = self._at("POST", "/", 201)
        download = self._at("GET", "/api/export/download?format=csv", 200)
        self.assertEqual(
            search,
            "[web] 14:48:02  GET   /api/search               200\n",
        )
        self.assertEqual(search.index("200"), home.index("201"))
        self.assertIn("GET   /api/search", search)
        self.assertIn("POST  /", home)
        self.assertTrue(download.endswith("  200\n"))
        self.assertIn("/api/export/download?format=csv", download)
        self.assertGreater(download.index("200"), search.index("200"))

    def test_quiet_config_and_progress_polls_and_browser_probes(self):
        cases = [
            ("GET", "/api/config?account=work", 200),
            ("GET", "/api/progress?task_id=abc", 200),
            ("GET", "/favicon.ico", 404),
            ("GET", "/robots.txt", 404),
            ("GET", "/apple-touch-icon.png", 404),
            ("GET", "/json/version", 404),
            ("GET", "/json", 404),
            ("GET", "/json/list", 404),
            ("GET", "/devtools/page/1", 404),
            ("GET", "/.well-known/appspecific/com.chrome.devtools.json", 404),
        ]
        for method, path, code in cases:
            with self.subTest(path=path, code=code):
                self.assertEqual(self._logged(self._handler(method, path), code), "")

    def test_account_and_update_checks_are_logged_with_peer(self):
        info = self._logged(self._handler("GET", "/api/info"), 200)
        update = self._logged(self._handler("GET", "/api/update"), 200)
        self.assertEqual(info, self._at("GET", "/api/info", 200, "127.0.0.1", clock=info[6:14]))
        self.assertEqual(
            update, self._at("GET", "/api/update", 200, "127.0.0.1", clock=update[6:14])
        )

    def test_devtools_probe_error_still_logged(self):
        line = self._logged(self._handler("GET", "/json/version"), 500)
        self.assertIn("/json/version", line)
        self.assertIn("127.0.0.1", line)
        self.assertTrue(line.endswith("500      127.0.0.1\n"))

    def test_status_column_padded_so_peer_lines_align(self):
        ok = self._at("GET", "/api/search", 200, "127.0.0.1")
        drop = self._at("GET", "/", "dropped", "127.0.0.1")
        miss = self._at("GET", "/nope", 404, "192.168.1.5")
        self.assertEqual(ok.index("127.0.0.1"), drop.index("127.0.0.1"))
        self.assertEqual(ok.index("127.0.0.1"), miss.index("192.168.1.5"))
        self.assertTrue(ok.startswith("[web] 14:48:02  GET   /api/search"))

    def test_repeated_homepage_loads_collapse(self):
        handler = self._handler("GET", "/")
        times = iter([0.0, 1.0, 31.0])
        with mock.patch.object(fofatoto.time, "monotonic", side_effect=lambda: next(times)):
            first = self._logged(handler, 200)
            second = self._logged(handler, 200)
            third = self._logged(handler, 200)
        self.assertEqual(first, self._at("GET", "/", 200, "127.0.0.1", clock=first[6:14]))
        self.assertEqual(second, "")
        self.assertIn("GET   /", third)
        self.assertTrue(third.endswith("200      127.0.0.1\n"))

    def test_progress_error_still_logged(self):
        line = self._logged(
            self._handler("GET", "/api/progress?task_id=abc"), 500
        )
        self.assertEqual(
            line, self._at("GET", "/api/progress", 500, "127.0.0.1", clock=line[6:14])
        )
        self.assertNotIn("task_id", line)

    def test_user_actions_include_client_ip(self):
        page = self._logged(self._handler("GET", "/"), 200)
        search = self._logged(self._handler("POST", "/api/search"), 200)
        download = self._logged(
            self._handler(
                "GET", "/api/export/download?task_id=abc&format=csv"
            ),
            200,
        )
        self.assertEqual(page, self._at("GET", "/", 200, "127.0.0.1", clock=page[6:14]))
        self.assertEqual(
            search, self._at("POST", "/api/search", 200, "127.0.0.1", clock=search[6:14])
        )
        self.assertEqual(
            download,
            self._at(
                "GET",
                "/api/export/download?format=csv",
                200,
                "127.0.0.1",
                clock=download[6:14],
            ),
        )
        self.assertNotIn("task_id", download)

    def test_ipv6_loopback_is_kept(self):
        line = self._logged(self._handler("POST", "/api/icon", peer="::1"), 200)
        self.assertEqual(line, self._at("POST", "/api/icon", 200, "::1", clock=line[6:14]))
        self.assertTrue(line.endswith("200      ::1\n"))

    def test_control_chars_do_not_break_the_line(self):
        line = self._logged(self._handler("GET", "/foo\nbar"), 404)
        self.assertEqual(line.count("\n"), 1)
        self.assertNotIn("\nbar", line)
        self.assertIn("GET   /foo", line)
        self.assertTrue(line.endswith("404      127.0.0.1\n"))

    def test_send_error_boilerplate_is_not_duplicated(self):
        handler = self._handler("GET", "/nope")
        self.assertEqual(
            self._logged(handler, error=("code %d, message %s", 400, "Bad Request")),
            "",
        )
        line = self._logged(handler, 400)
        self.assertEqual(line, self._at("GET", "/nope", 400, "127.0.0.1", clock=line[6:14]))

    def test_unexpected_log_error_is_kept(self):
        line = self._logged(
            self._handler("GET", "/"),
            error=("Request timed out: %r", TimeoutError("slow")),
        )
        self.assertIn("[web] 127.0.0.1 Request timed out:", line)


class WebClientDisconnectTest(unittest.TestCase):
    """客户端提前断开（BrokenPipeError 等）不再刷 traceback，只记一行 dropped。"""

    def _handler(self, method="GET", path="/", peer="100.112.135.120"):
        handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
        handler.command = method
        handler.path = path
        handler.client_address = (peer, 57082)
        return handler

    def _raise_in_base(self, exc):
        return mock.patch.object(
            fofatoto.http.server.BaseHTTPRequestHandler,
            "handle_one_request",
            side_effect=exc,
        )

    def _captured(self, fn, *args):
        buf = io.StringIO()
        with mock.patch.object(sys, "stderr", buf):
            fn(*args)
        return _plain_log(buf.getvalue())

    def test_broken_pipe_is_swallowed_and_logged_once(self):
        handler = self._handler("GET", "/")
        with self._raise_in_base(BrokenPipeError(32, "Broken pipe")):
            log = self._captured(handler.handle_one_request)
        self.assertTrue(handler.close_connection)
        self.assertEqual(log.count("\n"), 1)
        self.assertIn("GET   /", log)
        self.assertTrue(log.endswith("dropped  100.112.135.120\n"))

    def test_connection_reset_is_swallowed_too(self):
        handler = self._handler("POST", "/api/search")
        with self._raise_in_base(ConnectionResetError(104, "Connection reset")):
            log = self._captured(handler.handle_one_request)
        self.assertTrue(handler.close_connection)
        self.assertIn("POST  /api/search", log)
        self.assertTrue(log.endswith("dropped  100.112.135.120\n"))

    def test_no_dropped_when_status_was_already_recorded(self):
        # Bugbot：send_response 在头部阶段已调 log_request；正文/flush 阶段
        # 才断开的请求只留状态码那一行，不再重复补 dropped。
        handler = self._handler("POST", "/api/search")

        def served_then_broke():
            handler.log_request(200)
            raise BrokenPipeError(32, "Broken pipe")

        with mock.patch.object(
            fofatoto.http.server.BaseHTTPRequestHandler,
            "handle_one_request",
            side_effect=served_then_broke,
        ):
            log = self._captured(handler.handle_one_request)
        self.assertTrue(handler.close_connection)
        self.assertEqual(log.count("\n"), 1)
        self.assertIn("POST  /api/search", log)
        self.assertNotIn("dropped", log)

    def test_no_dropped_after_quiet_suppressed_status(self):
        # 被静默的轮询也已记账：断开不产生孤立的 dropped 噪音行。
        handler = self._handler("GET", "/api/progress?task_id=abc")

        def served_then_broke():
            handler.log_request(200)
            raise ConnectionResetError(104, "Connection reset")

        with mock.patch.object(
            fofatoto.http.server.BaseHTTPRequestHandler,
            "handle_one_request",
            side_effect=served_then_broke,
        ):
            log = self._captured(handler.handle_one_request)
        self.assertTrue(handler.close_connection)
        self.assertEqual(log, "")

    def test_drop_before_request_line_is_parsed(self):
        # 读请求行阶段就断开：command/path 尚不存在，也不能抛 traceback。
        handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
        with self._raise_in_base(ConnectionAbortedError(10053, "aborted")):
            log = self._captured(handler.handle_one_request)
        self.assertTrue(handler.close_connection)
        self.assertIn("dropped", log)

    def test_other_exceptions_still_propagate(self):
        handler = self._handler()
        with self._raise_in_base(ValueError("boom")):
            with self.assertRaises(ValueError):
                handler.handle_one_request()

    def test_server_handle_error_ignores_connection_errors(self):
        server = fofatoto._FofaHTTPServer.__new__(fofatoto._FofaHTTPServer)
        try:
            raise BrokenPipeError(32, "Broken pipe")
        except BrokenPipeError:
            log = self._captured(server.handle_error, object(), ("127.0.0.1", 1234))
        self.assertEqual(log, "")

    def test_server_handle_error_condenses_unexpected_exceptions(self):
        server = fofatoto._FofaHTTPServer.__new__(fofatoto._FofaHTTPServer)
        try:
            raise RuntimeError("boom")
        except RuntimeError:
            log = self._captured(server.handle_error, object(), ("127.0.0.1", 1234))
        self.assertEqual(log.count("\n"), 1)
        self.assertIn("RuntimeError: boom", log)
        self.assertNotIn("Traceback", log)

    def test_server_keeps_threading_defaults(self):
        self.assertTrue(fofatoto._FofaHTTPServer.daemon_threads)
        self.assertTrue(fofatoto._FofaHTTPServer.allow_reuse_address)


class WebAuthTokenTest(unittest.TestCase):
    """web_auth 令牌签发/校验：往返、密钥轮换、过期与畸形输入。"""

    def test_roundtrip_accepts_ascii_and_unicode_secrets(self):
        for secret in ("sec", "中文访问密钥", "with space"):
            with self.subTest(secret=secret):
                token = fofatoto.generate_web_auth_token(secret)
                self.assertTrue(fofatoto.verify_web_auth_token(token, secret))

    def test_other_secret_rejected(self):
        token = fofatoto.generate_web_auth_token("sec")
        self.assertFalse(fofatoto.verify_web_auth_token(token, "sec2"))

    def test_token_expires_after_ttl(self):
        now = 1700000000
        with mock.patch.object(fofatoto.time, "time", return_value=now):
            token = fofatoto.generate_web_auth_token("sec")
        with mock.patch.object(fofatoto.time, "time", return_value=now - 1):
            self.assertFalse(fofatoto.verify_web_auth_token(token, "sec"))
        with mock.patch.object(
            fofatoto.time, "time", return_value=now + fofatoto.WEB_AUTH_TOKEN_TTL - 1
        ):
            self.assertTrue(fofatoto.verify_web_auth_token(token, "sec"))
        with mock.patch.object(
            fofatoto.time, "time", return_value=now + fofatoto.WEB_AUTH_TOKEN_TTL
        ):
            self.assertFalse(fofatoto.verify_web_auth_token(token, "sec"))

    def test_malformed_tokens_rejected(self):
        good = fofatoto.generate_web_auth_token("sec")
        signature = good.split(".", 1)[1]
        bad = [
            "",
            "abc",
            "no-dot-here",
            ".",
            "only.",
            ".only",
            "123.bad",
            "12a.sig",
            "x" * 64,
            f"{'9' * 12}.{signature}",  # 超长时间戳
            f"-5.{signature}",  # 负数不是无符号整数
            f"٣.{signature}",  # 非 ASCII 数字同样拒绝
            f"123.abc额外",  # 非纯 ASCII 签名
        ]
        for token in bad:
            with self.subTest(token=token):
                self.assertFalse(fofatoto.verify_web_auth_token(token, "sec"))
        self.assertTrue(fofatoto.verify_web_auth_token(good, "sec"))

    def test_empty_secret_rejects_everything(self):
        # 空 secret 视为未配置：任何令牌都不放行（登录端点的失败封闭另一半）
        token = fofatoto.generate_web_auth_token("later")
        self.assertFalse(fofatoto.verify_web_auth_token(token, ""))
        self.assertFalse(fofatoto.verify_web_auth_token("", ""))


class WebAuthConfigTest(unittest.TestCase):
    """config.json 的 web_auth 解析：可省略、类型校验、公开状态。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.file = Path(self._tmp.name) / "config.json"

    def _load(self, payload) -> fofatoto.ConfigManager:
        self.file.write_text(json.dumps(payload), encoding="utf-8")
        cm = fofatoto.ConfigManager()
        cm.config_file = self.file
        cm.load()
        return cm

    def test_missing_web_auth_disabled(self):
        cm = self._load({"url": "https://fofa.info", "key": "k"})
        self.assertFalse(cm.web_auth_enabled)
        self.assertEqual(cm.web_auth_secret, "")

    def test_example_secrets_are_rejected_and_do_not_replace_active_login(self):
        for value in ("   ", "你的访问密钥", "请换成自己的访问密钥"):
            with self.subTest(value=value):
                invalid = {"web_auth": {"enabled": True, "secret": value}}
                self.assertIn("web_auth.secret", self._load(invalid).web_auth_settings()[2])
                cm = self._load({"web_auth": {"enabled": True, "secret": "existing-secret"}})
                self.file.write_text(json.dumps(invalid), encoding="utf-8")
                snap = cm.snapshot(force=True)
                self.assertEqual(snap.web_auth_settings(), (True, "existing-secret", ""))
                self.assertTrue(any("web_auth.secret" in issue for issue in snap.issues))

    def test_invalid_unicode_in_legacy_config_keeps_last_snapshot(self):
        cm = self._load({"url": "https://example.test", "key": "test-account-key"})
        self.file.write_text(json.dumps({"url": "https://example.test", "key": "\ud800"}), encoding="utf-8")
        with mock.patch.object(sys, "stderr", io.StringIO()):
            snap = cm.snapshot(force=True)
        self.assertIn("沿用上一次", snap.issues[0])
        self.assertEqual(snap.accounts[snap.default_account_id].key, "test-account-key")

    def test_web_auth_parsed(self):
        cm = self._load(
            {
                "url": "https://fofa.info",
                "key": "k",
                "web_auth": {"enabled": True, "secret": "tok"},
            }
        )
        self.assertTrue(cm.web_auth_enabled)
        self.assertEqual(cm.web_auth_secret, "tok")

    def test_non_dict_web_auth_reports_an_error(self):
        for bad in (True, "yes", ["x"], 1):
            with self.subTest(bad=bad):
                cm = self._load({"web_auth": bad})
                self.assertIn("web_auth", cm.web_auth_settings()[2])

    def test_non_str_secret_reports_an_error(self):
        cm = self._load({"web_auth": {"enabled": True, "secret": 12345}})
        self.assertEqual(cm.web_auth_secret, "")
        self.assertIn("web_auth.secret", cm.web_auth_settings()[2])

    def test_enabled_defaults_to_false_when_absent(self):
        cm = self._load({"web_auth": {"secret": "tok"}})
        self.assertFalse(cm.web_auth_enabled)

    def test_default_toml_keeps_web_auth_disabled(self):
        path = self.file.with_suffix(".toml")
        path.write_text(fofatoto.DEFAULT_CONFIG_TOML, encoding="utf-8")
        cm = fofatoto.ConfigManager(path).load()
        self.assertFalse(cm.web_auth_enabled)
        self.assertEqual(cm.web_auth_secret, "")

    def test_public_status_reports_flag_and_hides_secret(self):
        cm = self._load(
            {
                "url": "https://fofa.info",
                "key": "real-key",
                "web_auth": {"enabled": True, "secret": "top-secret"},
            }
        )
        status = cm.public_status()
        # 鉴权开关供已登录前端控制「退出登录」入口；secret 永不进入公开状态
        self.assertTrue(status["web_auth_enabled"])
        self.assertIn("web_auth", status["config_template"])
        self.assertNotIn("top-secret", json.dumps(status))

    def test_unchanged_config_uses_cache(self):
        cm = self._load({"web_auth": {"enabled": True, "secret": "tok"}})
        with mock.patch.object(Path, "read_text") as read_text:
            cm.load()
        read_text.assert_not_called()
        self.assertEqual(cm.web_auth_secret, "tok")

    def test_config_saved_during_read_reloads_on_next_request(self):
        old = {
            "url": "https://fofa.info", "key": "old-key",
            "web_auth": {"enabled": True, "secret": "old-secret"},
        }
        new = {
            "url": "https://fofa.info", "key": "new-key-longer",
            "web_auth": {"enabled": True, "secret": "new-secret-longer"},
        }
        self.file.write_text(json.dumps(old), encoding="utf-8")
        cm = fofatoto.ConfigManager()
        cm.config_file = self.file
        original_read = Path.read_text

        def save_after_read(path, *args, **kwargs):
            content = original_read(path, *args, **kwargs)
            self.file.write_text(json.dumps(new), encoding="utf-8")
            return content

        old_token = fofatoto.generate_web_auth_token("old-secret")
        with mock.patch.object(Path, "read_text", save_after_read):
            cm.load()
        self.assertEqual(cm.web_auth_secret, "old-secret")
        self.assertEqual(json.loads(self.file.read_text(encoding="utf-8")), new)

        cm.load()
        self.assertEqual(cm.web_auth_secret, "new-secret-longer")
        self.assertEqual(cm.get_client().key, "new-key-longer")
        self.assertEqual(json.loads(self.file.read_text(encoding="utf-8")), new)
        self.assertFalse(fofatoto.verify_web_auth_token(old_token, cm.web_auth_secret))
        new_token = fofatoto.generate_web_auth_token("new-secret-longer")
        self.assertTrue(fofatoto.verify_web_auth_token(new_token, cm.web_auth_secret))

    def test_invalid_config_is_retried_after_fixing_file(self):
        cm = self._load({"web_auth": {"enabled": True, "secret": "old"}})
        self.file.write_text('{"web_auth":', encoding="utf-8")
        with mock.patch.object(sys, "stderr", io.StringIO()):
            cm.load()
        self.file.write_text(
            json.dumps({"web_auth": {"enabled": True, "secret": "fixed-secret"}}),
            encoding="utf-8",
        )
        cm.load()
        self.assertEqual(cm.web_auth_secret, "fixed-secret")

    def test_concurrent_reloads_keep_values_and_cache_key_together(self):
        old = {"url": "https://fofa.info", "key": "old-key", "web_auth": {"enabled": True, "secret": "old-secret"}}
        new = {"url": "https://fofa.info", "key": "new-key-longer", "web_auth": {"enabled": True, "secret": "new-secret-longer"}}
        self.file.write_text(json.dumps(old), encoding="utf-8")
        cm = fofatoto.ConfigManager(self.file)
        old_read = threading.Event()
        new_progress = threading.Event()
        allow_old = threading.Event()
        allow_new = threading.Event()
        lock = threading.Lock()
        errors = []

        class ObservedLock:
            def __enter__(self):
                if threading.current_thread().name == "new-config-reader":
                    new_progress.set()
                lock.acquire()

            def __exit__(self, *args):
                lock.release()

        # Observe the second reader reaching either the lock or field publication.
        cm._load_lock = ObservedLock()
        original_read = Path.read_text
        original_auth = cm._load_web_auth

        def read_config(path, *args, **kwargs):
            content = original_read(path, *args, **kwargs)
            if threading.current_thread().name == "old-config-reader":
                old_read.set()
                if not allow_old.wait(3):
                    raise RuntimeError("old reader was not released")
            return content

        def load_auth(data):
            issue = original_auth(data)
            if threading.current_thread().name == "new-config-reader":
                new_progress.set()
                if not allow_new.wait(3):
                    raise RuntimeError("new reader was not released")
            return issue

        def load():
            try:
                cm.load()
            except BaseException as exc:
                errors.append(exc)

        first = threading.Thread(target=load, name="old-config-reader")
        second = threading.Thread(target=load, name="new-config-reader")
        with mock.patch.object(Path, "read_text", read_config), mock.patch.object(
            cm, "_load_web_auth", load_auth
        ):
            first.start()
            try:
                self.assertTrue(old_read.wait(3))
                self.file.write_text(json.dumps(new), encoding="utf-8")
                second.start()
                self.assertTrue(new_progress.wait(3))
                allow_old.set()
                first.join(3)
                self.assertFalse(first.is_alive())
            finally:
                allow_old.set()
                allow_new.set()
                first.join(3)
                if second.ident is not None:
                    second.join(3)
        self.assertFalse(second.is_alive())
        self.assertEqual(errors, [])
        for _ in range(3):
            cm.load()
            self.assertEqual(cm.get_client().key, new["key"])
            self.assertEqual(cm.web_auth_secret, new["web_auth"]["secret"])
        old_token = fofatoto.generate_web_auth_token("old-secret")
        self.assertFalse(fofatoto.verify_web_auth_token(old_token, cm.web_auth_secret))


class WebAuthGateTest(unittest.TestCase):
    """FofaWebHandler._web_auth_check 门卫：登录页/401 分流、热更新与吊销。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cm = fofatoto.ConfigManager()
        self.cm.config_file = Path(self._tmp.name) / "config.json"

    def _write_config(self, enabled, secret):
        self.cm.config_file.write_text(
            json.dumps(
                {
                    "url": "https://fofa.info",
                    "key": "k",
                    "web_auth": {"enabled": enabled, "secret": secret},
                }
            ),
            encoding="utf-8",
        )

    def _handler(self, cookie=None):
        handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
        handler.config_manager = self.cm
        handler.headers = {"Cookie": cookie} if cookie else {}
        handler._send_json = mock.Mock()
        handler._send_html = mock.Mock()
        return handler

    def test_disabled_passes_through(self):
        self._write_config(False, "sec")
        handler = self._handler()
        self.assertFalse(handler._web_auth_check("/api/search"))
        handler._send_json.assert_not_called()
        handler._send_html.assert_not_called()

    def test_api_rejected_with_401_json(self):
        self._write_config(True, "sec")
        handler = self._handler()
        self.assertTrue(handler._web_auth_check("/api/search"))
        handler._send_html.assert_not_called()
        data, status = handler._send_json.call_args[0][:2]
        self.assertEqual(status, 401)
        self.assertFalse(data["success"])
        self.assertIn("重新登录", data["error"])

    def test_root_serves_login_page(self):
        self._write_config(True, "sec")
        handler = self._handler()
        self.assertTrue(handler._web_auth_check("/"))
        handler._send_json.assert_not_called()
        handler._send_html.assert_called_once_with(fofatoto.WEB_LOGIN_HTML)

    def test_valid_cookie_passes(self):
        self._write_config(True, "sec")
        cookie = f"{fofatoto.WEB_AUTH_COOKIE_NAME}={fofatoto.generate_web_auth_token('sec')}"
        handler = self._handler(cookie=cookie)
        self.assertFalse(handler._web_auth_check("/api/search"))
        handler._send_json.assert_not_called()
        handler._send_html.assert_not_called()

    def test_secret_rotation_revokes_issued_token(self):
        self._write_config(True, "old")
        token = fofatoto.generate_web_auth_token("old")
        self._write_config(True, "new")  # 热更新：改密钥即全员下线
        handler = self._handler(cookie=f"{fofatoto.WEB_AUTH_COOKIE_NAME}={token}")
        self.assertTrue(handler._web_auth_check("/api/search"))

    def test_toggle_off_releases_gate_immediately(self):
        self._write_config(True, "sec")
        self.assertTrue(self._handler()._web_auth_check("/"))
        self._write_config(False, "sec")
        self.assertFalse(self._handler()._web_auth_check("/"))

    def test_enabled_with_empty_secret_stays_closed(self):
        self._write_config(True, "")
        handler = self._handler(cookie="fofatoto_auth=whatever")
        self.assertTrue(handler._web_auth_check("/"))

    def test_toml_empty_or_invalid_auth_keeps_the_active_policy(self):
        path = self.cm.config_file.with_suffix(".toml")
        self.cm = fofatoto.ConfigManager(path)
        accounts = '[[accounts]]\nurl = "https://fofa.info"\nkey = "auth-test-key"\n'
        auth = '[web_auth]\nenabled = true\nsecret = "toml-test-secret"\n'
        path.write_text(accounts + auth, encoding="utf-8")
        handler = self._handler()
        self.assertTrue(handler._web_auth_check("/api/config"))
        token = fofatoto.generate_web_auth_token("toml-test-secret")
        authed = self._handler(cookie=f"{fofatoto.WEB_AUTH_COOKIE_NAME}={token}")

        edits = (
            "",
            accounts,
            'web_auth = false\n' + accounts,
            accounts + auth.replace("enabled = true", 'enabled = "false"'),
            accounts + auth.replace('secret = "toml-test-secret"', "secret = 123"),
            accounts + '[web_auth]\nenabled = true\n',
        )
        for index, config in enumerate(edits):
            with self.subTest(edit=index):
                path.write_text(config, encoding="utf-8")
                self.assertTrue(handler._web_auth_check("/api/config"))
                self.assertEqual(handler._send_json.call_args.args[1], 401)
                self.assertFalse(authed._web_auth_check("/api/config"))
                status = self.cm.public_status()
                self.assertTrue(status["web_auth_enabled"])
                self.assertEqual(status["configured"], bool(config))
                self.assertTrue(status["config_issues"])
                self.assertNotIn("toml-test-secret", json.dumps(status))

        self.assertIn("web_auth.secret", self.cm.config_issues[0])
        path.write_text(accounts + '[web_auth]\nenabled = true\nsecret = ""\n', encoding="utf-8")
        self.assertTrue(authed._web_auth_check("/api/config"))
        self.assertEqual(self.cm.web_auth_settings()[:2], (True, ""))
        path.write_text(accounts + "[web_auth]\nenabled = false\n", encoding="utf-8")
        self.assertFalse(handler._web_auth_check("/api/config"))

    def test_legacy_json_retains_an_existing_secret_when_omitted(self):
        self._write_config(True, "working-secret")
        self.cm.load()
        config = json.loads(self.cm.config_file.read_text(encoding="utf-8"))
        del config["web_auth"]["secret"]
        self.cm.config_file.write_text(json.dumps(config), encoding="utf-8")
        self.assertEqual(self.cm.web_auth_settings()[:2], (True, "working-secret"))
        self.assertIn("web_auth.secret", self.cm.config_issues[0])
        fresh = fofatoto.ConfigManager(self.cm.config_file)
        self.assertEqual(fresh.web_auth_settings()[:2], (True, ""))

    def test_malformed_web_auth_at_startup_blocks_access(self):
        self.cm.config_file.write_text(
            '{"url":"https://fofa.info","key":"auth-test-key","web_auth":"invalid"}',
            encoding="utf-8",
        )
        handler = self._handler()
        self.assertTrue(handler._web_auth_check("/api/config"))
        data, status = handler._send_json.call_args.args
        self.assertEqual(status, 503)
        self.assertIn("web_auth", data["error"])
        self.assertNotIn("auth-test-key", data["error"])

    def test_first_toml_parse_failure_blocks_access_until_the_file_is_fixed(self):
        path = self.cm.config_file.with_suffix(".toml")
        self.cm = fofatoto.ConfigManager(path)
        good = (
            '[[accounts]]\nname = "个人账号"\n'
            'url = "https://fofa.info"\nkey = "auth-test-key"\n'
            '[web_auth]\nenabled = true\nsecret = "private-web-test-secret"\n'
        )
        path.write_text(good + 'secret = "should-not-leak"\n', encoding="utf-8")
        handler = self._handler()
        handler._read_body = mock.Mock()
        with mock.patch.object(sys, "stderr", io.StringIO()) as stderr:
            self.assertTrue(handler._web_auth_check("/"))
            self.assertTrue(handler._web_auth_check("/api/search"))
            handler._handle_login()
        page, code = handler._send_html.call_args.args
        self.assertEqual(code, 503)
        self.assertIn(str(path), page)
        self.assertIn("第 8 行", page)
        for call in handler._send_json.call_args_list:
            self.assertEqual(call.args[1], 503)
        response_text = page + repr(handler._send_json.call_args_list) + stderr.getvalue()
        for secret in ("auth-test-key", "private-web-test-secret", "should-not-leak"):
            self.assertNotIn(secret, response_text)
        handler._read_body.assert_not_called()

        path.write_text(good, encoding="utf-8")
        self.assertTrue(handler._web_auth_check("/api/search"))
        self.assertEqual(handler._send_json.call_args.args[1], 401)
        token = fofatoto.generate_web_auth_token("private-web-test-secret")
        authed = self._handler(cookie=f"{fofatoto.WEB_AUTH_COOKIE_NAME}={token}")
        self.assertFalse(authed._web_auth_check("/api/search"))
        path.write_text(good + 'secret = "should-not-leak"\n', encoding="utf-8")
        with mock.patch.object(sys, "stderr", io.StringIO()):
            self.assertTrue(handler._web_auth_check("/api/search"))
            self.assertFalse(authed._web_auth_check("/api/search"))
            self.assertEqual(self.cm.get_client().key, "auth-test-key")

    def test_garbage_cookies_rejected(self):
        self._write_config(True, "sec")
        cookies = (
            None,
            "other=value",
            f"{fofatoto.WEB_AUTH_COOKIE_NAME}=garbage",
            f"{fofatoto.WEB_AUTH_COOKIE_NAME}=123.abc",
            f"{fofatoto.WEB_AUTH_COOKIE_NAME}=",
            f"noise; {fofatoto.WEB_AUTH_COOKIE_NAME}=++; ok=1",
        )
        for cookie in cookies:
            with self.subTest(cookie=cookie):
                self.assertTrue(self._handler(cookie=cookie)._web_auth_check("/api/search"))


class WebAuthHandlerRouteTest(unittest.TestCase):
    """do_GET / do_POST 入口必须调用鉴权门卫。

    WebAuthGateTest 只直接调用 _web_auth_check。删掉 do_GET/do_POST 里的
    门卫后那些用例仍绿；这里走真实入口：未带 Cookie 的受保护路由必须 401
    且不得进入业务处理，登录/退出白名单仍可达，有效 Cookie 放行。
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cm = fofatoto.ConfigManager()
        self.cm.config_file = Path(self._tmp.name) / "config.json"
        self.cm.config_file.write_text(
            json.dumps(
                {
                    "url": "https://fofa.info",
                    "key": "k",
                    "web_auth": {"enabled": True, "secret": "sec"},
                }
            ),
            encoding="utf-8",
        )

    def _handler(self, path, cookie=None):
        handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
        handler.config_manager = self.cm
        handler.path = path
        handler.headers = {"Cookie": cookie} if cookie else {}
        handler._send_json = mock.Mock()
        handler._send_html = mock.Mock()
        return handler

    def _assert_unauthorized(self, handler):
        handler._send_html.assert_not_called()
        data, status = handler._send_json.call_args[0][:2]
        self.assertEqual(status, 401)
        self.assertFalse(data["success"])
        self.assertIn("重新登录", data["error"])

    def test_post_search_without_cookie_is_401(self):
        handler = self._handler("/api/search")
        handler._handle_search = mock.Mock()
        handler.do_POST()
        handler._handle_search.assert_not_called()
        self._assert_unauthorized(handler)

    def test_post_query_conversion_without_cookie_is_401(self):
        handler = self._handler("/api/query/convert")
        handler._handle_query_convert = mock.Mock()
        handler.do_POST()
        handler._handle_query_convert.assert_not_called()
        self._assert_unauthorized(handler)

    def test_post_aggregate_search_without_cookie_is_401(self):
        handler = self._handler("/api/search/aggregate")
        handler._handle_aggregate_search = mock.Mock()
        handler.do_POST()
        handler._handle_aggregate_search.assert_not_called()
        self._assert_unauthorized(handler)

    def test_get_update_without_cookie_is_401(self):
        handler = self._handler("/api/update")
        handler._handle_update = mock.Mock()
        handler.do_GET()
        handler._handle_update.assert_not_called()
        self._assert_unauthorized(handler)

    def test_post_login_reaches_handler_without_cookie(self):
        handler = self._handler("/api/auth/login")
        handler._handle_login = mock.Mock()
        handler.do_POST()
        handler._handle_login.assert_called_once()
        handler._send_json.assert_not_called()
        handler._send_html.assert_not_called()

    def test_post_logout_reaches_handler_without_cookie(self):
        handler = self._handler("/api/auth/logout")
        handler._handle_logout = mock.Mock()
        handler.do_POST()
        handler._handle_logout.assert_called_once()
        handler._send_json.assert_not_called()
        handler._send_html.assert_not_called()

    def test_valid_cookie_reaches_post_icon(self):
        cookie = (
            f"{fofatoto.WEB_AUTH_COOKIE_NAME}="
            f"{fofatoto.generate_web_auth_token('sec')}"
        )
        handler = self._handler("/api/icon", cookie=cookie)
        handler._handle_icon = mock.Mock()
        handler.do_POST()
        handler._handle_icon.assert_called_once()
        handler._send_json.assert_not_called()
        handler._send_html.assert_not_called()

    def test_search_uses_the_config_that_authorized_its_request(self):
        path = self.cm.config_file
        old = {
            "url": "https://fofa.info", "key": "before-test-key",
            "web_auth": {"enabled": True, "secret": "before-test-secret"},
        }
        new = {
            "url": "https://fofa.info", "key": "after-rotated-test-key",
            "web_auth": {"enabled": True, "secret": "after-rotated-test-secret"},
        }
        path.write_text(json.dumps(old), encoding="utf-8")
        cookie_name = fofatoto.WEB_AUTH_COOKIE_NAME
        cookie = f"{cookie_name}={fofatoto.generate_web_auth_token(old['web_auth']['secret'])}"
        handler = self._handler("/api/search", cookie)
        handler._read_body = mock.Mock(return_value={"query": "q", "fields": "host"})
        check_auth = handler._web_auth_check

        def rotate_after_auth(path_to_check):
            denied = check_auth(path_to_check)
            path.write_text(json.dumps(new), encoding="utf-8")
            self.assertEqual(self.cm.get_client().key, new["key"])
            return denied

        payload = FakeResponse({"error": False, "size": 1, "results": [["example.test"]]})
        with mock.patch.object(urllib.request, "urlopen", return_value=payload) as upstream:
            with mock.patch.object(handler, "_web_auth_check", side_effect=rotate_after_auth):
                handler.do_POST()
            self.assertTrue(handler._send_json.call_args.args[0]["success"])
            params = urllib.parse.parse_qs(urllib.parse.urlparse(_outbound_url(upstream.call_args.args[0])).query)
            self.assertEqual(params["key"], [old["key"]])

            handler.do_POST()
            self._assert_unauthorized(handler)
            upstream.assert_called_once()
            new_token = fofatoto.generate_web_auth_token(new["web_auth"]["secret"])
            handler.headers = {"Cookie": f"{cookie_name}={new_token}"}
            handler.do_POST()
            self.assertTrue(handler._send_json.call_args.args[0]["success"])
            params = urllib.parse.parse_qs(urllib.parse.urlparse(_outbound_url(upstream.call_args.args[0])).query)
            self.assertEqual(params["key"], [new["key"]])


class WebAuthLoginLogoutTest(unittest.TestCase):
    """POST /api/auth/login 与 /api/auth/logout 端点契约（__new__ + mock 通道）"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cm = fofatoto.ConfigManager()
        self.cm.config_file = Path(self._tmp.name) / "config.json"
        # 登录失败计数是进程级全局状态，用例间必须清零
        self.throttle = self.enterContext(mock.patch.object(fofatoto, "_login_throttle", fofatoto._LoginThrottle()))

    def _write_config(self, enabled, secret):
        self.cm.config_file.write_text(
            json.dumps(
                {
                    "url": "https://fofa.info",
                    "key": "k",
                    "web_auth": {"enabled": enabled, "secret": secret},
                }
            ),
            encoding="utf-8",
        )

    def _handler(self, body=None, body_error=None):
        handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
        handler.config_manager = self.cm
        if body_error is not None:
            handler._read_body = mock.Mock(side_effect=body_error)
        else:
            handler._read_body = mock.Mock(return_value=body or {})
        sent = {}

        def fake_send_json(data, status=200, extra_headers=None):
            sent.update(json=data, status=status, extra_headers=extra_headers)

        def fake_send_error(error, status=200, data=None):
            sent.update(error=error, status=status, data=data)

        handler._send_json = mock.Mock(side_effect=fake_send_json)
        handler._send_error = mock.Mock(side_effect=fake_send_error)
        return handler, sent

    @staticmethod
    def _issued_token(sent) -> str:
        headers = sent.get("extra_headers") or []
        cookie = next((v for k, v in headers if k == "Set-Cookie"), None)
        return cookie.split("=", 1)[1].split(";", 1)[0]

    def test_success_sets_secure_cookie(self):
        self._write_config(True, "sec")
        handler, sent = self._handler({"secret": "sec"})
        with mock.patch.object(fofatoto.time, "sleep") as msleep:
            handler._handle_login()
        msleep.assert_not_called()
        handler._send_error.assert_not_called()
        self.assertTrue(sent["json"]["success"])
        cookie = next(
            v for k, v in (sent["extra_headers"] or []) if k == "Set-Cookie"
        )
        self.assertIn(f"{fofatoto.WEB_AUTH_COOKIE_NAME}=", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertIn(f"Max-Age={fofatoto.WEB_AUTH_TOKEN_TTL}", cookie)
        self.assertTrue(
            fofatoto.verify_web_auth_token(self._issued_token(sent), "sec")
        )

    def test_wrong_secret_delayed_and_rejected(self):
        self._write_config(True, "sec")
        handler, sent = self._handler({"secret": "nope"})
        with mock.patch.object(fofatoto.time, "sleep") as msleep:
            handler._handle_login()
        msleep.assert_called_once_with(1)
        handler._send_json.assert_not_called()
        self.assertEqual(sent["error"], "访问密钥错误")
        self.assertEqual(sent["status"], 401)

    def test_empty_configured_secret_guides_user(self):
        self._write_config(True, "")
        handler, sent = self._handler({"secret": "whatever"})
        with mock.patch.object(fofatoto.time, "sleep"):
            handler._handle_login()
        handler._send_json.assert_not_called()
        self.assertEqual(sent["status"], 401)
        self.assertIn("web_auth.secret", str(sent["error"]))
        self.assertEqual(sent["data"]["config_path"], str(self.cm.config_file))

    def test_auth_disabled_login_rejected(self):
        self._write_config(False, "sec")
        handler, sent = self._handler({"secret": "sec"})
        with mock.patch.object(fofatoto.time, "sleep"):
            handler._handle_login()
        handler._send_json.assert_not_called()
        self.assertIn("未开启", str(sent["error"]))
        self.assertEqual(sent["status"], 401)

    def test_non_string_secret_treated_as_empty(self):
        self._write_config(True, "sec")
        handler, sent = self._handler({"secret": 123})
        with mock.patch.object(fofatoto.time, "sleep") as msleep:
            handler._handle_login()
        msleep.assert_called_once_with(1)
        self.assertEqual(sent["error"], "访问密钥错误")

    def test_unicode_secret_roundtrip(self):
        # 非 ASCII 密钥必须可用：比较与签名均按 bytes 处理
        self._write_config(True, "中文访问密钥")
        handler, sent = self._handler({"secret": "中文访问密钥"})
        with mock.patch.object(fofatoto.time, "sleep"):
            handler._handle_login()
        handler._send_error.assert_not_called()
        self.assertTrue(
            fofatoto.verify_web_auth_token(self._issued_token(sent), "中文访问密钥")
        )

    def test_invalid_body_rejected_with_401(self):
        self._write_config(True, "sec")
        handler, sent = self._handler(
            body_error=fofatoto.FofaAPIError("Invalid request body: boom")
        )
        handler._handle_login()
        handler._send_json.assert_not_called()
        self.assertEqual(sent["status"], 401)

    def test_non_object_json_body_rejected_with_401(self):
        self._write_config(True, "sec")
        for payload in ([], ["secret"], None, "sec", 123, True):
            with self.subTest(payload=payload):
                handler, sent = self._handler()
                del handler._read_body
                body = json.dumps(payload).encode("utf-8")
                handler.headers = {"Content-Length": str(len(body))}
                handler.rfile = io.BytesIO(body)
                handler._handle_login()
                handler._send_json.assert_not_called()
                self.assertEqual(sent["status"], 401)
                self.assertIsInstance(sent["error"], fofatoto.FofaAPIError)

    def test_logout_clears_cookie(self):
        handler, sent = self._handler()
        handler._handle_logout()
        self.assertTrue(sent["json"]["success"])
        cookie = next(
            v for k, v in (sent["extra_headers"] or []) if k == "Set-Cookie"
        )
        self.assertIn(f"{fofatoto.WEB_AUTH_COOKIE_NAME}=", cookie)
        self.assertIn("Max-Age=0", cookie)
        self.assertIn("SameSite=Strict", cookie)


class WebAuthLoginRateLimitTest(unittest.TestCase):
    """登录失败全局限流：滑动窗口、冷却快速拒绝、成功清账。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cm = fofatoto.ConfigManager()
        self.cm.config_file = Path(self._tmp.name) / "config.json"
        self._write_config(True, "sec")
        self.throttle = self.enterContext(mock.patch.object(fofatoto, "_login_throttle", fofatoto._LoginThrottle()))

    def _write_config(self, enabled, secret):
        self.cm.config_file.write_text(
            json.dumps(
                {
                    "url": "https://fofa.info",
                    "key": "k",
                    "web_auth": {"enabled": enabled, "secret": secret},
                }
            ),
            encoding="utf-8",
        )

    def _handler(self, body):
        handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
        handler.config_manager = self.cm
        handler._read_body = mock.Mock(return_value=body)
        sent = {}
        handler._send_json = mock.Mock(
            side_effect=lambda data, status=200, extra_headers=None: sent.update(
                json=data, status=status, extra_headers=extra_headers
            )
        )
        handler._send_error = mock.Mock(
            side_effect=lambda error, status=200, data=None: sent.update(
                error=error, status=status, data=data
            )
        )
        return handler, sent

    def _frozen_clock(self, start=1700000000.0):
        state = {"now": start}
        clock = mock.patch.object(fofatoto.time, "time", side_effect=lambda: state["now"])
        return clock, state

    def test_window_allows_threshold_then_fast_reject(self):
        limit = fofatoto._WEB_AUTH_LOGIN_MAX_FAILS
        clock, _ = self._frozen_clock()
        with clock, mock.patch.object(fofatoto.time, "sleep") as msleep:
            for i in range(limit):
                handler, sent = self._handler({"secret": "wrong"})
                handler._handle_login()
                self.assertEqual(
                    sent["status"], 401, f"attempt #{i} should pass"
                )
            self.assertEqual(msleep.call_count, limit)
            # 超过阈值：进入冷却，快速拒绝，不再 sleep
            handler, sent = self._handler({"secret": "wrong"})
            handler._handle_login()
            self.assertEqual(sent["status"], 429)
            self.assertIn("过于频繁", sent["json"]["error"])
            self.assertFalse(sent["json"]["success"])
            self.assertEqual(msleep.call_count, limit)

    def test_correct_secret_rejected_during_cooldown(self):
        limit = fofatoto._WEB_AUTH_LOGIN_MAX_FAILS
        clock, state = self._frozen_clock()
        with clock, mock.patch.object(fofatoto.time, "sleep"):
            for _ in range(limit):
                handler, _ = self._handler({"secret": "wrong"})
                handler._handle_login()
            # 冷却期内连正确密钥也拒，剩余秒数进入文案
            handler, sent = self._handler({"secret": "sec"})
            handler._handle_login()
            self.assertEqual(sent["status"], 429)
            self.assertIn("秒后再试", sent["json"]["error"])

    def test_failure_window_belongs_to_one_throttle_across_handlers(self):
        now = 1700000000.0
        for _ in range(fofatoto._WEB_AUTH_LOGIN_MAX_FAILS):
            self.assertTrue(self.throttle.record_failure(now))
        self.assertFalse(self.throttle.record_failure(now))
        self.assertGreater(self.throttle.remaining(now), 0)
        self.assertEqual(fofatoto._LoginThrottle().remaining(now), 0)

    def test_cooldown_expires_when_window_slides(self):
        base = 1700000000.0
        for _ in range(fofatoto._WEB_AUTH_LOGIN_MAX_FAILS):
            self.throttle.record_failure(base)
        self.assertGreater(
            self.throttle.remaining(base + 1),
            0,
        )
        # 冷却时长结束后窗口记录滑出，不再拒绝
        self.assertEqual(
            self.throttle.remaining(
                base + fofatoto._WEB_AUTH_LOGIN_COOLDOWN + 0.001
            ),
            0.0,
        )

    def test_success_resets_fail_counter(self):
        clock, state = self._frozen_clock()
        with clock, mock.patch.object(fofatoto.time, "sleep"):
            for _ in range(fofatoto._WEB_AUTH_LOGIN_MAX_FAILS - 1):
                handler, _ = self._handler({"secret": "wrong"})
                handler._handle_login()
            handler, sent = self._handler({"secret": "sec"})
            handler._handle_login()
            self.assertTrue(sent["json"]["success"])
            self.assertEqual(self.throttle.remaining(state["now"]), 0.0)
            self.assertEqual(list(self.throttle._failures), [])

    def test_disabled_and_unconfigured_rejects_do_not_count(self):
        clock, state = self._frozen_clock()
        with clock, mock.patch.object(fofatoto.time, "sleep") as msleep:
            self._write_config(False, "sec")
            handler, _ = self._handler({"secret": "whatever"})
            handler._handle_login()
            self._write_config(True, "")
            handler, _ = self._handler({"secret": "whatever"})
            handler._handle_login()
            self.assertEqual(list(self.throttle._failures), [])
            msleep.assert_not_called()

    def test_parallel_burst_sleeps_only_up_to_cap(self):
        # 冷却检查与记账若分两次加锁，并行失败会同时看到空窗口并全部 sleep。
        # 先把所有请求挡在第一次检查返回之前，迫使它们一起冲过检查再记账。
        extra = 8
        n = fofatoto._WEB_AUTH_LOGIN_MAX_FAILS + extra
        entered = threading.Barrier(n)
        real_cooldown = self.throttle.remaining
        wave = {"open": False}

        def cooldown(now):
            result = real_cooldown(now)
            if not wave["open"]:
                entered.wait(timeout=5)
                wave["open"] = True
            return result

        statuses = []
        status_lock = threading.Lock()

        def attempt():
            handler, sent = self._handler({"secret": "wrong"})
            handler._handle_login()
            with status_lock:
                statuses.append(sent["status"])

        with (
            mock.patch.object(
                self.throttle, "remaining", side_effect=cooldown
            ),
            mock.patch.object(fofatoto.time, "sleep") as msleep,
        ):
            threads = [threading.Thread(target=attempt) for _ in range(n)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=5)
            self.assertTrue(all(not thread.is_alive() for thread in threads))
            self.assertEqual(msleep.call_count, fofatoto._WEB_AUTH_LOGIN_MAX_FAILS)
            msleep.assert_called_with(1)

        self.assertEqual(statuses.count(401), fofatoto._WEB_AUTH_LOGIN_MAX_FAILS)
        self.assertEqual(statuses.count(429), extra)
        self.assertEqual(
            len(self.throttle._failures), fofatoto._WEB_AUTH_LOGIN_MAX_FAILS
        )


class WebAuthLoginTemplateTest(unittest.TestCase):
    """登录页与主页面的静态断言。"""

    def test_login_page_wires_form_without_placeholders(self):
        html = fofatoto.WEB_LOGIN_HTML
        self.assertIn('id="secretInput"', html)
        self.assertIn("/api/auth/login", html)
        self.assertNotRegex(html, r"__[A-Za-z]+__")

    def test_main_ui_wires_conditional_logout_and_right_opening_settings(self):
        html = fofatoto.render_web_html()
        self.assertIn('id="logoutBtn"', html)
        self.assertIn('onclick="logoutWebAuth()"', html)
        self.assertIn("function logoutWebAuth()", html)
        self.assertIn("toggleLogoutItem(!!d.web_auth_enabled)", html)
        # 设置弹窗锚定左缘向右展开（此前 right:0 向左铺开不直观）
        self.assertIn(
            "settings-popup{display:none;position:absolute;top:100%;left:0;", html
        )
        self.assertNotIn(
            "settings-popup{display:none;position:absolute;top:100%;right:0", html
        )

    def test_token_ttl_is_thirty_days(self):
        self.assertEqual(fofatoto.WEB_AUTH_TOKEN_TTL, 30 * 86400)


class AccountStatusDisplayTest(unittest.TestCase):
    def test_cli_redacts_keys_in_successful_account_responses(self):
        key = "status-test+/key"
        encoded = urllib.parse.quote(key, safe="")
        nested = urllib.parse.quote(encoded, safe="")
        for info_api, payload in (
            ("", {"expiration": f"到期 {key}\n下一行", "vip_level": encoded, "remain_api_data": nested}),
            ("https://relay.example/info", {
                "valid": True, "expireTime": f"到期 {encoded}", "totalRemaining": key,
                "todayRemaining": nested, "firstUsedAt": {"unexpected": "private-detail"},
            }),
        ):
            client = fofatoto.FofaClient("https://example.test", key, info_api)
            with (
                self.subTest(info_api=info_api),
                mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse(payload)),
                mock.patch.object(sys, "stdout", io.StringIO()) as output,
            ):
                fofatoto.print_account_status(client)
                text = output.getvalue()
                self.assertIn("到期 ***", text)
                for secret in (key, encoded, nested, "private-detail", "\n下一行"):
                    self.assertNotIn(secret, text)

    def test_check_distinguishes_empty_responses_from_zero_quota(self):
        client = fofatoto.FofaClient("https://example.test", "status-test-key")
        for payload, expected in (({}, False), ({"remain_api_query": 0, "isvip": False}, True)):
            with (
                self.subTest(payload=payload),
                mock.patch.object(client, "get_usage", return_value=payload),
                mock.patch.object(sys, "stdout", io.StringIO()),
                mock.patch.object(sys, "stderr", io.StringIO()),
            ):
                self.assertIs(fofatoto.print_account_status(client), expected)

    def test_check_reports_lookup_failure_without_blocking_other_modes(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "account.toml"
            config.write_text(
                '[[accounts]]\nurl = "https://example.test"\nkey = "status-test-key"\n',
                encoding="utf-8",
            )
            for arg in ("--check", "-c", "sample"):
                with (
                    self.subTest(arg=arg),
                    mock.patch.object(sys, "argv", ["fofatoto.py", "--config", str(config), arg]),
                    mock.patch.object(sys, "stdout", io.StringIO()),
                    mock.patch.object(sys, "stderr", io.StringIO()) as errors,
                    mock.patch.object(fofatoto, "announce_update"),
                    mock.patch.object(fofatoto, "handle_single_mode") as single,
                    mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse(
                        {"error": True, "errmsg": "denied status-test-key"}
                    )),
                ):
                    if arg == "sample":
                        fofatoto.main()
                        single.assert_called_once()
                    else:
                        with self.assertRaises(SystemExit) as exit_status:
                            fofatoto.main()
                        self.assertEqual(exit_status.exception.code, 1)
                        single.assert_not_called()
                    self.assertIn("denied ***", errors.getvalue())
                    self.assertNotIn("status-test-key", errors.getvalue())

    def _output(self, info):
        client = mock.Mock()
        client.get_usage.return_value = info
        output = io.StringIO()
        with mock.patch.object(sys, "stdout", output):
            fofatoto.print_account_status(client)
        return output.getvalue()

    def test_official_query_limits_shown_without_point_balances(self):
        output = self._output({
            "isvip": True, "fofa_server": True, "vip_level": 2,
            "remain_api_query": -1, "remain_api_data": -1,
            "remain_free_point": 5000, "fofa_point": 8,
        })
        self.assertIn("剩余查询次数", output)
        self.assertIn("剩余查询数量", output)
        self.assertEqual(output.count("—"), 2)
        self.assertNotIn("F 点", output)
        self.assertNotIn("5000", output)

    def test_official_zero_monthly_limits_are_shown(self):
        output = self._output({
            "remain_api_query": 0, "remain_api_data": 0,
            "remain_free_point": 0, "fofa_point": 0,
        })
        for label in ("剩余查询次数", "剩余查询数量"):
            self.assertIn(label, output)
        self.assertNotIn("F 点", output)

    def test_official_blank_query_limits_show_placeholders(self):
        output = self._output({"remain_api_query": "", "remain_api_data": " \t"})
        self.assertIn("剩余查询次数", output)
        self.assertIn("剩余查询数量", output)
        self.assertEqual(output.count("—"), 2)

    def test_relay_keeps_its_own_quota_display(self):
        output = self._output({
            "relay": True, "isvip": True,
            "remain_api_query": "不限", "today_remaining": 97,
        })
        self.assertIn("剩余查询", output)
        self.assertIn("不限", output)
        self.assertIn("今日剩余", output)
        self.assertNotIn("F 点", output)

    def test_cli_check_displays_hunter_enterprise_points(self):
        payload = {"code": 200, "data": {
            "type": "企业子账号", "rest_equity_point": 45000,
            "enterprise_info": {"account": "private-test-account"},
        }}
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "hunter.toml"
            config.write_text('[[accounts]]\nprovider = "hunter"\nkey = "hunter-test-key"\n', encoding="utf-8")
            with (
                mock.patch.object(sys, "argv", ["fofatoto.py", "--config", str(config), "-c"]),
                mock.patch.object(sys, "stdout", output),
                mock.patch.object(fofatoto, "announce_update"),
                mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse(payload)),
            ):
                fofatoto.main()
        text = output.getvalue()
        self.assertIn("Hunter 账号", text)
        self.assertIn("企业子账号", text)
        self.assertIn("剩余权益积分", text)
        self.assertIn("45000", text)
        self.assertNotIn("免费积分", text)
        self.assertNotIn("private-test-account", text)

    def test_http_error_body_is_bounded_and_closed(self):
        limit = 64 * 1024
        for size in (limit, limit + 1, limit * 4):
            with self.subTest(size=size):
                data = b'{"message":"denied test-token"}'.ljust(size)
                body = io.BytesIO(data)
                error = urllib.error.HTTPError("https://example.test", 503, "Unavailable", {}, body)
                with mock.patch.object(error, "read", wraps=error.read) as read:
                    message, retryable = fofatoto._http_error_detail(error, "test-token")
                read.assert_called_once_with(limit + 1)
                self.assertTrue(body.closed)
                self.assertTrue(retryable)
                self.assertEqual(message, "denied ***" if size == limit else "HTTP Error 503: Unavailable")

    def test_hunter_check_fails_on_rejected_account(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "hunter.toml"
            config.write_text('[[accounts]]\nprovider = "hunter"\nkey = "hunter-test-key"\n', encoding="utf-8")
            with (
                mock.patch.object(sys, "argv", ["fofatoto.py", "--check", "--config", str(config)]),
                mock.patch.object(sys, "stdout", io.StringIO()),
                mock.patch.object(sys, "stderr", io.StringIO()) as errors,
                mock.patch.object(fofatoto, "announce_update"),
                mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse(
                    {"code": 401, "message": "denied hunter-test-key"}
                )),
                self.assertRaises(SystemExit) as exit_status,
            ):
                fofatoto.main()
            self.assertEqual(exit_status.exception.code, 1)
            self.assertIn("denied ***", errors.getvalue())
            self.assertNotIn("hunter-test-key", errors.getvalue())

    def test_hunter_rejects_account_errors_and_redacts_its_key(self):
        client = fofatoto.HunterClient("https://hunter.qianxin.com", "test+key/example")
        for payload in (
            {"code": 401, "message": "认证失败: test%2Bkey%2Fexample"},
            {"code": 200, "data": []},
        ):
            with (
                self.subTest(code=payload["code"]),
                mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse(payload)),
                self.assertRaises(fofatoto.FofaAPIError) as error,
            ):
                client.get_usage()
            self.assertNotIn("test%2Bkey%2Fexample", str(error.exception))

    def test_cli_rejects_hunter_non_check_modes(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "hunter.toml"
            config.write_text('[[accounts]]\nprovider = "hunter"\nkey = "hunter-test-key"\n', encoding="utf-8")
            for extra in (["ip=1.1.1.1"], ["--icon", "example.com"], ["-b", "targets.txt"]):
                stderr = io.StringIO()
                with (
                    self.subTest(extra=extra),
                    mock.patch.object(sys, "argv", ["fofatoto.py", "--no-update-check", "--config", str(config), *extra]),
                    mock.patch.object(sys, "stdout", io.StringIO()),
                    mock.patch.object(sys, "stderr", stderr),
                    mock.patch.object(fofatoto, "announce_update"),
                ):
                    with self.assertRaises(SystemExit) as cm:
                        fofatoto.main()
                self.assertEqual(cm.exception.code, 1)
                self.assertIn("普通查询请使用 Web 即时预览", stderr.getvalue())


class AccountInfoCacheTest(unittest.TestCase):
    """/api/info 缓存与本地计次：命中缓存不打真实接口，中转站余额本地扣减，
    闲时（无导出任务）才后台刷新；忙时与失败退避期内都不触发真实请求。"""

    USAGE = {
        "isvip": True,
        "remain_api_query": 100,
        "expiration": "2027-01-01",
        "vip_level": "2",
    }

    def setUp(self):
        self.enterContext(_isolated_account_cache())
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def _client(self, outcomes, url="https://fofa.info", key="k"):
        """outcomes 逐次弹出（最后一个重复使用）：dict=成功载荷，str=抛 FofaAPIError"""
        client = mock.Mock()
        client.base_url = url
        client.key = key
        calls = []

        def get_usage():
            calls.append(time.time())
            item = outcomes.pop(0) if len(outcomes) > 1 else outcomes[0]
            if isinstance(item, str):
                raise fofatoto.FofaAPIError(item)
            return dict(item)

        client.get_usage.side_effect = get_usage
        return client, calls

    def _handler(self, client):
        handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
        account = mock.Mock()
        account.make_client.return_value = client
        handler.config_manager = mock.Mock()
        handler.config_manager.account_status.side_effect = lambda *args, **kwargs: (account, {})
        handler._send_json = mock.Mock()
        return handler

    def _served(self, handler) -> dict:
        return handler._send_json.call_args[0][0]["data"]

    @staticmethod
    def _state(client):
        scope = fofatoto._preview_cache_scope(client.base_url, client.key)
        return fofatoto._account_cache._states[scope]

    def _age_state(self, client, seconds: float) -> None:
        with fofatoto._account_cache._lock:
            self._state(client).fetched_at -= seconds

    @staticmethod
    def _wait_for(condition, timeout=3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return True
            time.sleep(0.02)
        return condition()

    def test_cache_instances_isolate_usage_and_budget_for_the_same_client(self):
        client, calls = self._client([dict(self.USAGE, relay=True, today_remaining=5)])
        left, right = fofatoto._AccountInfoCache(), fofatoto._AccountInfoCache()
        for cache in (left, right):
            cache.payload(client, idle=True)
        self.assertIs(left.budget(client), left.budget(client))
        self.assertIsNot(left.budget(client), right.budget(client))
        left.note_usage(3, client)
        left.note_usage(0, client)
        for cache, expected in ((left, (97, 3)), (right, (100, 5))):
            data = cache.payload(client, idle=True)
            self.assertEqual((data["remain_api_query"], data["today_remaining"]), expected)
        self.assertEqual(len(calls), 2)

    def test_first_call_fetches_and_caches(self):
        client, calls = self._client([self.USAGE])
        handler = self._handler(client)
        handler._handle_info()
        d = self._served(handler)
        self.assertTrue(d["server_ok"])
        self.assertEqual(d["remain_api_query"], 100)
        self.assertEqual(len(calls), 1)

    def test_hunter_points_refresh_after_live_queries_including_during_a_balance_read(self):
        client = fofatoto.HunterClient(fofatoto.HUNTER_BASE_URL, "sample-key")
        query = 'ip="192.0.2.9"'
        balance = iter([12, 8, 0])

        def read_balance():
            points = next(balance)
            if points == 8:
                # 余额按请求开始时取样，随后完成的第二次查询应触发下一次刷新。
                client.search(query, size=10, fields=["ip"])
            return {"rest_equity_point": points}

        response = FakeResponse({"code": 200, "data": {"total": 1, "arr": [{"ip": "192.0.2.9"}]}})
        with (
            mock.patch.object(client, "get_usage", side_effect=read_balance) as info,
            mock.patch.object(urllib.request, "urlopen", return_value=response) as upstream,
            mock.patch.object(threading.Thread, "start", autospec=True, side_effect=lambda thread: thread.run()),
        ):
            self.assertEqual(fofatoto._account_cache.payload(client, idle=True)["rest_equity_point"], 12)
            client.search(query, size=10, fields=["ip"])
            self.assertTrue(fofatoto._account_cache.payload(client, idle=True)["pending_refresh"])
            snapshot = fofatoto._account_cache.payload(client, idle=True)
            self.assertEqual(snapshot["rest_equity_point"], 8)
            self.assertTrue(snapshot["pending_refresh"])
            snapshot = fofatoto._account_cache.payload(client, idle=True)
            self.assertEqual(snapshot["rest_equity_point"], 0)
            self.assertFalse(snapshot["pending_refresh"])
            self.assertEqual(upstream.call_count, 2)
            self.assertEqual(info.call_count, 3)

    def test_account_fields_are_safe_for_json_and_cache(self):
        client, calls = self._client([{
            "username": "demo status-test-key", "remain_api_query": 0,
            "nickname": "demo\ud800name",
            "vip_level": float("nan"), "expiration": float("inf"), "avatar": ["private"],
        }], key="status-test-key")
        handler = self._handler(client)
        for _ in range(2):
            handler._handle_info()
            data = self._served(handler)
            self.assertEqual(data["username"], "demo ***")
            self.assertEqual(data["nickname"], "demo name")
            self.assertEqual(data["remain_api_query"], 0)
            for name in ("vip_level", "expiration", "avatar"):
                self.assertNotIn(name, data)
            json.dumps(data, allow_nan=False, ensure_ascii=False).encode("utf-8")
        self.assertEqual(len(calls), 1)

    def test_failed_account_message_is_safe_to_display(self):
        client, _ = self._client(["denied\nstatus-test-key\ud800!"], key="status-test-key")
        handler = self._handler(client)
        handler._handle_info()
        self.assertEqual(self._served(handler)["error"], "denied *** !")

    def test_platform_info_preserves_daily_remaining_including_zero(self):
        client, _ = self._client(
            [{"source": "platform", "dailyRemaining": 0, "remain_api_query": 7}],
            url="https://relay.example",
        )
        handler = self._handler(client)
        handler._handle_info()
        data = self._served(handler)
        self.assertEqual(data["dailyRemaining"], 0)
        self.assertEqual(data["remain_api_query"], 7)

    def test_non_object_relay_response_uses_failure_backoff(self):
        client = fofatoto.FofaClient("https://relay.example", "sample-key", "https://relay.example/account")
        handler = self._handler(client)
        with (
            mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse(None)) as upstream,
            mock.patch.object(fofatoto.time, "time", return_value=1000),
        ):
            handler._handle_info()
            self.assertFalse(self._served(handler)["server_ok"])
            self.assertIn("JSON 对象", self._served(handler)["error"])
            handler._handle_info()
        self.assertEqual(upstream.call_count, 1)
        self.assertTrue(self._state(client).error)

    def test_relay_unknown_total_remains_unknown_after_a_query(self):
        client, _ = self._client([dict(self.USAGE, relay=True, remain_api_query=-1)])
        handler = self._handler(client)
        handler._handle_info()
        fofatoto._account_cache.note_usage(3, client)
        handler._handle_info()
        self.assertEqual(self._served(handler)["remain_api_query"], -1)

    def test_delayed_refresh_updates_only_its_account(self):
        for failure in (False, True):
            with self.subTest(failure=failure), _isolated_account_cache():
                old, calls_old = self._client([self.USAGE], key="old-key")
                new, calls_new = self._client(
                    [dict(self.USAGE, remain_api_query=200)], key="new-key"
                )
                handler_old, handler_new = self._handler(old), self._handler(new)
                handler_old._handle_info()
                entered, release = threading.Event(), threading.Event()

                def delayed_usage():
                    entered.set()
                    if not release.wait(3):
                        raise RuntimeError("refresh was not released")
                    if failure:
                        raise fofatoto.FofaAPIError("old account refresh failed")
                    return dict(self.USAGE, remain_api_query=80)

                old.get_usage.side_effect = delayed_usage
                self._age_state(old, fofatoto._ACCOUNT_INFO_TTL + 1)
                handler_old._handle_info()
                try:
                    self.assertTrue(entered.wait(3))
                    handler_new._handle_info()
                    handler_old._handle_info()
                    self.assertEqual(self._served(handler_old)["remain_api_query"], 100)
                    self.assertTrue(self._served(handler_old)["pending_refresh"])
                    self.assertEqual(old.get_usage.call_count, 2)
                finally:
                    release.set()
                    self.assertTrue(self._wait_for(lambda: not self._state(old).inflight))

                handler_old._handle_info()
                self.assertEqual(self._served(handler_old)["remain_api_query"], 100 if failure else 80)
                handler_new._handle_info()
                self.assertEqual(self._served(handler_new)["remain_api_query"], 200)
                self.assertEqual(len(calls_old), 1)
                self.assertEqual(len(calls_new), 1)

    def test_refresh_arguments_keep_the_original_account_before_thread_start(self):
        old, _ = self._client([self.USAGE, dict(self.USAGE, remain_api_query=80)], key="old-key")
        new, _ = self._client([dict(self.USAGE, remain_api_query=200)], key="new-key")
        handler_old, handler_new = self._handler(old), self._handler(new)
        handler_old._handle_info()
        self._age_state(old, fofatoto._ACCOUNT_INFO_TTL + 1)
        with mock.patch.object(fofatoto.threading, "Thread") as thread:
            handler_old._handle_info()
            worker = thread.call_args.kwargs
            handler_new._handle_info()
            worker["target"](*worker["args"])
        handler_old._handle_info()
        handler_new._handle_info()
        self.assertEqual(self._served(handler_old)["remain_api_query"], 80)
        self.assertEqual(self._served(handler_new)["remain_api_query"], 200)

    def test_concurrent_first_requests_share_one_fetch_per_account(self):
        old, _ = self._client([self.USAGE], key="old-key")
        new, _ = self._client([dict(self.USAGE, remain_api_query=200)], key="new-key")
        first, second, unrelated = self._handler(old), self._handler(old), self._handler(new)
        entered, release = threading.Event(), threading.Event()

        def delayed_usage():
            entered.set()
            if not release.wait(3):
                raise RuntimeError("initial fetch was not released")
            return dict(self.USAGE)

        old.get_usage.side_effect = delayed_usage
        worker = threading.Thread(target=first._handle_info)
        worker.start()
        try:
            self.assertTrue(entered.wait(3))
            second._handle_info()
            self.assertIsNone(self._served(second)["server_ok"])
            self.assertTrue(self._served(second)["pending_refresh"])
            unrelated._handle_info()
            self.assertEqual(self._served(unrelated)["remain_api_query"], 200)
        finally:
            release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        second._handle_info()
        self.assertEqual(self._served(second)["remain_api_query"], 100)
        old.get_usage.assert_called_once()

    def test_cache_hit_no_refetch_and_local_decrement(self):
        client, calls = self._client([dict(self.USAGE, relay=True)])
        handler = self._handler(client)
        handler._handle_info()
        fofatoto._account_cache.note_usage(30, client)
        handler._handle_info()
        d = self._served(handler)
        self.assertEqual(len(calls), 1)  # 缓存期内不再打真实接口
        self.assertTrue(d["server_ok"])
        self.assertEqual(d["remain_api_query"], 70)
        self.assertEqual(d["local_used"], 30)
        self.assertFalse(d["pending_refresh"])

    def test_relay_daily_remaining_counts_queries_instead_of_rows(self):
        client, calls = self._client([
            dict(self.USAGE, relay=True, remain_api_query="不限", today_remaining=100)
        ])
        handler = self._handler(client)
        handler._handle_info()
        fofatoto._account_cache.note_usage(30, client)
        fofatoto._account_cache.note_usage(0, client)
        handler._handle_info()
        data = self._served(handler)
        self.assertEqual(data["today_remaining"], 98)
        self.assertEqual(data["remain_api_query"], "不限")
        self.assertEqual(data["local_used"], 30)
        self.assertEqual(len(calls), 1)

    def test_relay_daily_remaining_counts_retry_success_once(self):
        client = fofatoto.FofaClient("https://fafaapi.info", "test-key")
        handler = self._handler(client)
        usage = dict(self.USAGE, relay=True, today_remaining=100)
        responses = [
            urllib.error.HTTPError("https://fafaapi.info/", 429, "Too Many Requests", {}, None),
            FakeResponse({"error": False, "size": 2, "results": [["a.example"], ["b.example"]]}),
        ]
        with (
            mock.patch.object(client, "get_usage", return_value=usage),
            mock.patch.object(urllib.request, "urlopen", side_effect=responses) as urlopen,
            mock.patch.object(fofatoto, "_sleep_interruptible"),
        ):
            handler._handle_info()
            client.search("q", fields="host")
            handler._handle_info()
        self.assertEqual(urlopen.call_count, 2)
        self.assertEqual(self._served(handler)["today_remaining"], 99)
        self.assertEqual(self._served(handler)["remain_api_query"], 98)

    def test_failed_search_does_not_decrement_daily_remaining(self):
        client = fofatoto.FofaClient("https://fafaapi.info", "test-key")
        handler = self._handler(client)
        with (
            mock.patch.object(client, "get_usage", return_value=dict(self.USAGE, relay=True, today_remaining=100)),
            mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse({
                "error": True, "errmsg": "[-700] Invalid key",
            })),
        ):
            handler._handle_info()
            with self.assertRaises(fofatoto.FofaAPIError):
                client.search("q", fields="host")
            handler._handle_info()
        self.assertEqual(self._served(handler)["today_remaining"], 100)

    def test_daily_remaining_refresh_resets_local_estimate(self):
        client, _ = self._client([
            dict(self.USAGE, relay=True, today_remaining=100),
            dict(self.USAGE, relay=True, today_remaining=97),
        ])
        handler = self._handler(client)
        handler._handle_info()
        fofatoto._account_cache.note_usage(20, client)
        handler._handle_info()
        self.assertEqual(self._served(handler)["today_remaining"], 99)
        self._age_state(client, fofatoto._ACCOUNT_INFO_TTL + 1)
        handler._handle_info()
        self.assertTrue(self._wait_for(lambda: not self._state(client).inflight))
        handler._handle_info()
        self.assertEqual(self._served(handler)["today_remaining"], 97)
        fofatoto._account_cache.note_usage(2, client)
        handler._handle_info()
        self.assertEqual(self._served(handler)["today_remaining"], 96)

    def test_daily_remaining_preserves_unavailable_values_and_clamps_zero(self):
        for value, expected in ((None, None), ("不限", "不限"), (-1, -1), ("0", 0), (1, 0)):
            with self.subTest(value=value), _isolated_account_cache():
                client, _ = self._client([dict(self.USAGE, relay=True, today_remaining=value)])
                handler = self._handler(client)
                handler._handle_info()
                fofatoto._account_cache.note_usage(10, client)
                fofatoto._account_cache.note_usage(10, client)
                handler._handle_info()
                self.assertEqual(self._served(handler)["today_remaining"], expected)

    def test_official_negative_limits_are_not_changed_by_local_usage(self):
        usage = dict(
            self.USAGE, remain_api_query=-1, remain_api_data=-1,
            remain_free_point=5000, fofa_point=8,
        )
        client, calls = self._client([usage])
        handler = self._handler(client)
        handler._handle_info()
        fofatoto._account_cache.note_usage(1, client)
        handler._handle_info()
        d = self._served(handler)
        for name in ("remain_api_query", "remain_api_data", "remain_free_point", "fofa_point"):
            self.assertEqual(d[name], usage[name])
        self.assertEqual(len(calls), 1)

    def test_official_monthly_queries_are_not_decremented_by_result_rows(self):
        usage = dict(
            self.USAGE, remain_api_query=100, remain_api_data=20000,
            remain_free_point=5000, fofa_point=8,
        )
        client, calls = self._client([usage])
        handler = self._handler(client)
        handler._handle_info()
        fofatoto._account_cache.note_usage(10000, client)
        handler._handle_info()
        d = self._served(handler)
        for name in ("remain_api_query", "remain_api_data", "remain_free_point", "fofa_point"):
            self.assertEqual(d[name], usage[name])
        self.assertEqual(len(calls), 1)

    def test_numeric_string_remaining_decremented(self):
        client, _ = self._client(
            [{"relay": True, "valid": True, "remain_api_query": "500"}]
        )
        handler = self._handler(client)
        handler._handle_info()
        fofatoto._account_cache.note_usage(20, client)
        handler._handle_info()
        d = self._served(handler)
        self.assertEqual(d["remain_api_query"], 480)

    def test_na_remaining_kept_but_local_used_reported(self):
        client, _ = self._client(
            [{"relay": True, "valid": True, "remain_api_query": "N/A"}]
        )
        handler = self._handler(client)
        handler._handle_info()
        fofatoto._account_cache.note_usage(5, client)
        handler._handle_info()
        d = self._served(handler)
        self.assertEqual(d["remain_api_query"], "N/A")
        self.assertEqual(d["local_used"], 5)

    def test_failure_served_during_backoff_without_refetch(self):
        client, calls = self._client(["获取用量失败: 81100"])
        handler = self._handler(client)
        handler._handle_info()
        d = self._served(handler)
        self.assertFalse(d["server_ok"])
        self.assertIn("获取用量失败", d["error"])
        handler._handle_info()  # 退避期内：不再打真实接口
        d2 = self._served(handler)
        self.assertFalse(d2["server_ok"])
        self.assertEqual(len(calls), 1)

    def test_backoff_elapsed_idle_retries_in_background(self):
        client, calls = self._client(["限流了", self.USAGE])
        handler = self._handler(client)
        handler._handle_info()  # 失败入缓存
        self._age_state(client, fofatoto._ACCOUNT_INFO_FAIL_TTL + 1)
        handler._handle_info()  # 退避结束且闲时 → 后台重试，先如实回失败
        d = self._served(handler)
        self.assertFalse(d["server_ok"])
        self.assertTrue(d["pending_refresh"])
        self.assertTrue(
            self._wait_for(
                lambda: len(calls) == 2 and not self._state(client).inflight
            )
        )
        handler._handle_info()  # 后台已写入成功缓存
        d2 = self._served(handler)
        self.assertTrue(d2["server_ok"])
        self.assertEqual(d2["remain_api_query"], 100)

    def test_stale_cache_refreshes_in_background_when_idle(self):
        client, calls = self._client(
            [dict(self.USAGE, relay=True), dict(self.USAGE, relay=True, remain_api_query=55)]
        )
        handler = self._handler(client)
        handler._handle_info()
        fofatoto._account_cache.note_usage(10, client)
        self._age_state(client, fofatoto._ACCOUNT_INFO_TTL + 1)
        handler._handle_info()  # 过期且闲时 → 立即回旧值（本地扣减）+ 后台刷新
        d = self._served(handler)
        self.assertEqual(d["remain_api_query"], 90)
        self.assertEqual(d["local_used"], 10)
        self.assertTrue(d["pending_refresh"])
        self.assertTrue(
            self._wait_for(
                lambda: len(calls) == 2 and not self._state(client).inflight
            )
        )
        handler._handle_info()  # 新缓存（55）；刷新时本地计数已重置，不再扣减
        d2 = self._served(handler)
        self.assertEqual(d2["remain_api_query"], 55)
        self.assertNotIn("local_used", d2)

    def test_busy_task_blocks_background_refresh(self):
        client, calls = self._client([self.USAGE])
        handler = self._handler(client)
        handler._handle_info()
        self._age_state(client, fofatoto._ACCOUNT_INFO_TTL + 1)
        task = fofatoto.ExportTask(task_id="t-info-busy", status="running")
        manager = self.enterContext(_isolated_export_manager())
        self.assertTrue(manager.register(task))
        handler._handle_info()  # 忙时：只回旧值，不触发刷新
        d = self._served(handler)
        self.assertEqual(d["remain_api_query"], 100)
        self.assertFalse(d["pending_refresh"])
        time.sleep(0.2)
        self.assertEqual(len(calls), 1)

    def test_first_request_for_other_credentials_fetches_synchronously(self):
        client1, calls1 = self._client([self.USAGE])
        handler1 = self._handler(client1)
        handler1._handle_info()
        client2, calls2 = self._client(
            [dict(self.USAGE, remain_api_query=7)],
            url="https://relay.example",
            key="k2",
        )
        handler2 = self._handler(client2)
        handler2._handle_info()
        d = self._served(handler2)
        self.assertEqual(d["remain_api_query"], 7)
        self.assertEqual(len(calls2), 1)
        self.assertEqual(len(calls1), 1)

    def test_account_switch_after_first_failure_fetches_new_account(self):
        client1, calls1 = self._client(["old-account-error"])
        handler1 = self._handler(client1)
        handler1._handle_info()

        client2, calls2 = self._client(
            [dict(self.USAGE, remain_api_query=7)], key="new-key"
        )
        handler2 = self._handler(client2)
        handler2._handle_info()
        d = self._served(handler2)
        self.assertEqual(len(calls2), 1)
        self.assertTrue(d["server_ok"])
        self.assertEqual(d["remain_api_query"], 7)
        self.assertEqual(len(calls1), 1)

    def test_failed_account_switch_uses_backoff_without_old_data(self):
        client1, _ = self._client([self.USAGE])
        self._handler(client1)._handle_info()

        client2, calls2 = self._client(["new-account-error"], key="new-key")
        handler2 = self._handler(client2)
        for _ in range(3):
            handler2._handle_info()
            d = self._served(handler2)
            self.assertFalse(d["server_ok"])
            self.assertEqual(d["error"], "new-account-error")
            self.assertNotIn("remain_api_query", d)
        self.assertEqual(len(calls2), 1)

    def test_failed_refresh_keeps_same_account_cache_and_local_usage(self):
        client, calls = self._client([dict(self.USAGE, relay=True), "refresh-error"])
        handler = self._handler(client)
        handler._handle_info()
        fofatoto._account_cache.note_usage(10, client)
        self._age_state(client, fofatoto._ACCOUNT_INFO_TTL + 1)
        handler._handle_info()
        self.assertTrue(self._served(handler)["pending_refresh"])
        self.assertTrue(
            self._wait_for(
                lambda: len(calls) == 2 and not self._state(client).inflight
            )
        )

        handler._handle_info()
        d = self._served(handler)
        self.assertTrue(d["server_ok"])
        self.assertEqual(d["remain_api_query"], 90)
        self.assertEqual(d["local_used"], 10)
        self.assertFalse(d["pending_refresh"])
        self.assertEqual(len(calls), 2)

    def test_inflight_old_query_does_not_decrement_new_account_balance(self):
        for old_url, new_url, old_key, new_key in (
            ("https://fafaapi.info", "https://fafaapi.info", "old-key", "new-longer-key"),
            ("https://fafaapi.info", "https://api.fafaapi.info", "same-key", "same-key"),
        ):
            with self.subTest(new_url=new_url, key_changed=old_key != new_key), _isolated_account_cache():
                path = Path(self._tmp.name) / "selected.json"
                path.write_text(json.dumps({"url": old_url, "key": old_key}), encoding="utf-8")
                handler = fofatoto.FofaWebHandler.__new__(fofatoto.FofaWebHandler)
                handler.config_manager = fofatoto.ConfigManager(path)
                handler._send_json = mock.Mock()
                started, release = threading.Event(), threading.Event()
                errors = []

                def old_query():
                    try:
                        old_client.search("q", size=2, fields="host", max_retries=1)
                    except Exception as exc:
                        errors.append(exc)

                thread = threading.Thread(target=old_query)

                def urlopen(url, timeout=None):
                    url = _outbound_url(url)
                    if "/api/v1/search/all" in url:
                        if threading.current_thread() is thread:
                            started.set()
                            if not release.wait(3):
                                raise TimeoutError("test query was not released")
                            return FakeResponse({"error": False, "size": 2, "results": [["a.example"], ["b.example"]]})
                        return FakeResponse({"error": False, "size": 1, "results": [["c.example"]]})
                    return FakeResponse({"valid": True, "totalRemaining": 100, "todayRemaining": 100})

                with mock.patch.object(urllib.request, "urlopen", side_effect=urlopen):
                    handler._handle_info()
                    old_client = handler.config_manager.get_client()
                    thread.start()
                    try:
                        self.assertTrue(started.wait(3))
                        path.write_text(json.dumps({"url": new_url, "key": new_key}), encoding="utf-8")
                        handler._handle_info()
                        self.assertEqual(self._served(handler)["remain_api_query"], 100)
                        release.set()
                        thread.join(3)
                        self.assertFalse(thread.is_alive())
                        self.assertFalse(errors)
                        self.assertEqual(self._state(old_client).rows, 2)

                        handler._handle_info()
                        d = self._served(handler)
                        self.assertEqual(d["remain_api_query"], 100)
                        self.assertEqual(d["today_remaining"], 100)
                        self.assertNotIn("local_used", d)

                        handler.config_manager.get_client().search("q", size=1, fields="host", max_retries=1)
                        handler._handle_info()
                        self.assertEqual(self._served(handler)["remain_api_query"], 99)
                        self.assertEqual(self._served(handler)["today_remaining"], 99)
                        self.assertEqual(self._served(handler)["local_used"], 1)
                    finally:
                        release.set()
                        thread.join(3)

    def test_switching_back_reuses_balance_and_counts_current_account(self):
        client_a, calls_a = self._client([dict(self.USAGE, relay=True)])
        client_b, _ = self._client([dict(self.USAGE, relay=True, remain_api_query=200)], key="key-b")
        handler_a, handler_b = self._handler(client_a), self._handler(client_b)
        handler_a._handle_info()
        fofatoto._account_cache.note_usage(30, client_a)
        handler_b._handle_info()
        fofatoto._account_cache.note_usage(5, client_b)
        handler_b._handle_info()
        self.assertEqual(self._served(handler_b)["remain_api_query"], 195)
        handler_a._handle_info()
        fofatoto._account_cache.note_usage(2, client_a)
        handler_a._handle_info()
        self.assertEqual(self._served(handler_a)["remain_api_query"], 68)
        self.assertEqual(self._served(handler_a)["local_used"], 32)
        self.assertEqual(len(calls_a), 1)

    def test_search_counts_quota_locally(self):
        payload = {
            "error": False,
            "size": 2,
            "results": [["a.com", "1.1.1.1"], ["b.com", "2.2.2.2"]],
        }
        client = fofatoto.FofaClient("https://fofa.info", "k")
        with mock.patch.object(
            urllib.request, "urlopen", lambda url, timeout=None: FakeResponse(payload)
        ):
            client.search("q", size=2, fields="host,ip")
        with fofatoto._account_cache._lock:
            used = self._state(client).rows
        self.assertEqual(used, 2)


class TerminalColorTest(unittest.TestCase):
    def test_detect_color_enables_windows_vt_without_terminal_env_vars(self):
        # 模拟双击 exe 或在原生 cmd.exe 运行：没有任何 WT_SESSION/TERM_PROGRAM 环境变量
        called = []

        def fake_enable():
            called.append(True)
            return True

        self.assertTrue(
            fofatoto._detect_color_enabled(
                env={}, interactive=True, os_name="nt", enable_windows_ansi=fake_enable,
            )
        )
        self.assertEqual(len(called), 1)

    def test_detect_color_falls_back_cleanly_when_windows_vt_unavailable(self):
        self.assertFalse(
            fofatoto._detect_color_enabled(
                env={}, interactive=True, os_name="nt", enable_windows_ansi=lambda: False,
            )
        )
        self.assertTrue(
            fofatoto._detect_color_enabled(
                env={"WT_SESSION": "1"}, interactive=True, os_name="nt", enable_windows_ansi=lambda: False,
            )
        )

    def test_detect_color_respects_no_color_force_color_and_redirect(self):
        called = []

        def fake_enable():
            called.append(True)
            return True

        self.assertFalse(
            fofatoto._detect_color_enabled(
                env={"NO_COLOR": "1", "FORCE_COLOR": "1"}, interactive=True, os_name="nt", enable_windows_ansi=fake_enable,
            )
        )
        self.assertEqual(called, [])
        self.assertFalse(
            fofatoto._detect_color_enabled(
                env={}, interactive=False, os_name="nt", enable_windows_ansi=fake_enable,
            )
        )
        self.assertEqual(called, [])
        self.assertTrue(
            fofatoto._detect_color_enabled(
                env={"FORCE_COLOR": "1"}, interactive=False, os_name="nt", enable_windows_ansi=fake_enable,
            )
        )
        self.assertEqual(len(called), 1)
        self.assertTrue(
            fofatoto._detect_color_enabled(
                env={}, interactive=True, os_name="posix", enable_windows_ansi=fake_enable,
            )
        )

    def test_enable_windows_ansi_ensures_processed_output_and_vt(self):
        set_modes = []

        class FakeKernel32:
            def __init__(self):
                self.GetStdHandle = mock.Mock(side_effect=[101, 102])
                self.GetConsoleMode = mock.Mock(side_effect=self._get_mode)
                self.SetConsoleMode = mock.Mock(side_effect=self._set_mode)

            @staticmethod
            def _get_mode(_handle, mode_ptr):
                # 模拟仅开启 ENABLE_VIRTUAL_TERMINAL_PROCESSING 而缺少 ENABLE_PROCESSED_OUTPUT 的控制台
                mode_ptr._obj.value = 0x0004
                return 1

            @staticmethod
            def _set_mode(handle, mode):
                set_modes.append((handle, mode))
                return 1

        fake_k32 = FakeKernel32()
        # 仅替换被测模块的引用，全局改写 os.name 会让 Linux 的 ctypes 加载 Windows 符号。
        with (
            mock.patch.object(fofatoto, "os") as platform_os,
            mock.patch("ctypes.WinDLL", return_value=fake_k32, create=True),
        ):
            platform_os.name = "nt"
            self.assertTrue(fofatoto._enable_windows_ansi())
        self.assertEqual(set_modes, [(101, 0x0001 | 0x0004), (102, 0x0001 | 0x0004)])


def _browser_check_html() -> str:
    """在真实页面脚本前安装模拟接口，测试不读取配置，也不访问平台。"""
    mocks = r"""
<script>
const initialAccount=location.hash==="#other"?"other":"fofa";
sessionStorage.setItem("fofatoto_web_account_id_fofa",initialAccount);
const sampleConfig={config_instance:"smoke",config_revision:1,accounts:[
  {id:"fofa",name:"First",provider:"fofa",cache_scope:"mock-fofa"},
  {id:"other",name:"Second",provider:"fofa",cache_scope:"mock-other"},
  {id:"hunter",name:"Hunter",provider:"hunter",cache_scope:"mock-hunter"}
]};
const sample={
  provider:"hunter",account_id:"hunter",cache_scope:"mock-hunter",
  total:777,unique_ips:99,consume_quota:13,rest_quota_text:"9",
  results:[{ip:"192.0.2.2",port:82,component:[{name:"test",version:"2"}]},
           {ip:"192.0.2.1",port:80,component:[]}],
  columns:["ip","port","component"]
};
let searches=0,forced=0,failed=false,stopAfter=false,errors=[],delayInfo=null,lastSearchBody=null,holdSearch=null;
window.addEventListener("error",event=>errors.push(event.message));
window.addEventListener("unhandledrejection",event=>errors.push(String(event.reason)));
window.fetch=async function(url,options){
  let data={};
  if(url.startsWith("/api/config")){
    if(url.includes("reload=1"))forced++;
    if(failed){failed=false;throw Error("offline verification")}
    data=sampleConfig;
  }else if(url.startsWith("/api/info")){
    const id=new URL(url,location.href).searchParams.get("account_id");
    const account=sampleConfig.accounts.find(item=>item.id===id);
    data={...sampleConfig,...account,account_id:id,server_ok:true,username:account.name};
    if(delayInfo&&id==="fofa")await delayInfo;
  }else if(url.startsWith("/api/search")){
    searches++;
    lastSearchBody=options&&options.body?JSON.parse(options.body):null;
    if(holdSearch)await holdSearch(options&&options.signal);
    data=sample;
    if(stopAfter)failed=true;
  }else if(url!=="/api/update")throw Error("unexpected request "+url);
  return {json:async()=>({success:true,data})};
};
</script>"""
    checks = r"""
<pre id="checks" style="position:fixed;top:0;left:0;z-index:10000;background:#fff;color:#111">Running</pre>
<script>
window.addEventListener("load",async()=>{
  const report=document.getElementById("checks");
  let count=0;
  function ok(condition,label){if(!condition)throw Error(label);count++}
  const metrics=()=>document.getElementById("statsBar").textContent;
  const tip=()=>document.querySelector("#statsBar .stat-item").title;
  const change=(id,value)=>{
    const el=document.getElementById(id);
    if(el.type==="checkbox")el.checked=value;else el.value=value;
    el.dispatchEvent(new Event("change",{bubbles:true}));
  };
  try{
    await accountSession.read();
    const buttons=document.querySelectorAll('button[onclick="accountSession.reload(false,true)"]');
    buttons.forEach(button=>button.click());
    ok(forced===2,"manual reload");
    const original=accountSession.fofa.id;
    ok(original===initialAccount,"tab selection");
    change("fofaAccountSelect","fofa");
    let release;
    delayInfo=new Promise(resolve=>{release=resolve});
    const late=accountSession.loadInfo(accountSession.fofa);
    change("fofaAccountSelect","other");
    release();delayInfo=null;
    await late;
    ok(accountSession.fofa.id==="other"&&accountSession.fofa.info?.account_id==="other","late profile");
    ok(accountSession.hunter.id==="hunter","independent selection");
    ok(sessionStorage.getItem(accountSession.fofa.storageKey)==="other","save tab selection");
    accountSession.sync({...sampleConfig,config_revision:0,accounts:[]},"smoke");
    ok(accountSession.config.accounts.length===3,"ignore stale revision");
    ok(!accountSession.sync({...sampleConfig,config_instance:"old"},"old"),"ignore old service");
    change("fofaAccountSelect",original);

    const digest="A".repeat(32);
    iconPairs.remember("-123",digest);
    iconPairs.remember("１２３",digest);
    iconPairs.remember("-456","invalid");
    ok(iconPairs.active("-123")["-123"]===digest.toLowerCase(),"normalize icon pair");
    ok(!iconPairs.active("１２３ -456"),"reject invalid icon pair");
    ok(createIconPairs(WEB_RULES.iconPairs).active(digest)["-123"]===digest.toLowerCase(),"reload icon pair");
    change("previewCacheEnabled",true);
    await previewCache.clear();
    const hunterPreviewEls=Array.from(document.querySelectorAll("[data-hunter-preview]"));
    ok(hunterPreviewEls.length>0&&hunterPreviewEls.every(el=>el.hidden),"hunter range hidden on fofa");
    setInstantProvider("hunter");
    ok(hunterPreviewEls.every(el=>!el.hidden),"hunter range visible on hunter");
    ok(getHunterTimeRange()==="1m","hunter range default");
    ok(mapQueryField("component")==="app.name"&&mapQueryField("domain")==="domain.suffix"&&mapQueryField("domain",true)==="domain"&&mapQueryField("asset_tag")==="web.tag"&&mapQueryField("icp_exception")==="icp.is_exception"&&!mapQueryField("is_risk_protocol"),"hunter native");
    setInstantSyntax("fofa");
    ok(mapQueryField("component")===""&&mapQueryField("domain")==="domain"&&mapQueryField("domain",true)==="host","hunter cross");
    setInstantSyntax("hunter");
    stopAfter=true;
    await doInstantSearch("offline",false,"hunter");
    ok(searches===1&&lastSearchBody?.hunter_time_range==="1m"&&!preview.data&&previewRequest.pending,"hold on config failure");
    stopAfter=false;
    await doInstantSearch("offline",false,"hunter");
    ok(searches===1&&preview.data&&!previewRequest.pending,"resume pending");
    ok(metrics().includes("777")&&metrics().includes("99")&&tip().includes("13"),"initial counts");
    document.querySelector("#resultsTable th").click();
    ok(preview.view[0].port===80&&preview.data.results[0].port===82,"sort independence");
    ok(tip().includes("13")&&metrics().includes("99")&&metrics().includes("777"),"sort keeps quota");
    addExclusion("port","80");
    ok(preview.view.length===1&&!metrics().includes("99")&&tip().includes("13"),"exclude");
    let out;
    downloadPreviewBlob=content=>{out=content};
    exportPreview("json");
    ok(JSON.parse(out).length===1&&JSON.parse(out)[0].component[0].name==="test","raw export");
    removeExclusion(0);
    ok(metrics().includes("99"),"unfilter");
    await doInstantSearch("offline",false,"hunter");
    ok(preview.cached&&searches===1&&!tip().includes("13"),"IndexedDB hit");
    sortBy("port");
    ok(!tip().includes("13"),"cached sort");
    const rate=previewCache.hitRate(),old=previewCache.generation;
    await previewCache.clear();
    ok(preview.view.length===2&&previewCache.hitRate()===rate,"clear preserves view and stats");
    await previewCache.write("old",sample,old);
    ok(!await previewCache.read("old"),"stale write");
    const pending=previewCache.write("toggle",sample,previewCache.generation);
    change("previewCacheEnabled",false);
    change("previewCacheEnabled",true);
    await pending;
    ok(!await previewCache.read("toggle"),"toggle invalidates writes");
    await previewCache.write("partial",{...sample,partial:true},previewCache.generation);
    ok(!await previewCache.read("partial"),"partial result");
    await previewCache.write("empty",{...sample,results:[]},previewCache.generation);
    ok(!await previewCache.read("empty"),"empty positive page");
    for(let i=0;i<=50;i++)await previewCache.write("entry"+i,sample,previewCache.generation);
    ok(!await previewCache.read("entry0")&&await previewCache.read("entry50"),"LRU");
    await previewCache.clear();

    await doInstantSearch("range-test",false,"hunter");
    ok(searches===2&&lastSearchBody?.hunter_time_range==="1m","1m search sent");
    change("instantHunterTimeRange","6m");
    await doInstantSearch("range-test",false,"hunter");
    ok(searches===3&&lastSearchBody?.hunter_time_range==="6m"&&!preview.cached,"6m skips 1m cache");
    await doInstantSearch("range-test",false,"hunter");
    ok(searches===3&&preview.cached,"6m hits cache");
    change("instantHunterTimeRange","1m");
    await doInstantSearch("range-test",false,"hunter");
    ok(searches===3&&preview.cached,"1m still hits cache");
    ok(previewCacheKey("s",{query:"q",fields:"ip",size:10,full:false,hunter_time_range:"1m"})===JSON.stringify([1,"s","q","ip",10,false]),"1m single cache key compat");
    ok(previewCacheKey("s",{query:"q",fields:"ip",size:10,full:false,hunter_time_range:"6m"})!==previewCacheKey("s",{query:"q",fields:"ip",size:10,full:false,hunter_time_range:"1y"}),"6m vs 1y single cache key");
    ok(previewCacheKey("a",{canonicalQueries:["f","h"],fields:"ip",size:10,full:false,hunter_time_range:"1m"})===JSON.stringify([4,"a",["f","h"],"ip",10,false]),"1m agg cache key compat");
    ok(previewCacheKey("a",{canonicalQueries:["f","h"],fields:"ip",size:10,full:false,hunter_time_range:"6m"})!==previewCacheKey("a",{canonicalQueries:["f","h"],fields:"ip",size:10,full:false,hunter_time_range:"1y"}),"6m vs 1y agg cache key");
    await previewCache.clear();

    ok(Array.from(document.getElementById("instantHunterSize").options).some(o=>o.value==="2000")&&!Array.from(document.getElementById("instantHunterSize").options).some(o=>o.value==="5000"),"hunter 2000 limit");
    ok(Array.from(document.getElementById("instantAggregateSize").options).some(o=>o.value==="2000")&&!Array.from(document.getElementById("instantAggregateSize").options).some(o=>o.value==="5000"),"aggregate 2000 limit");
    change("instantHunterSize","500");
    let searchStarted;
    const onSearchStarted=new Promise(resolve=>{searchStarted=resolve});
    holdSearch=signal=>new Promise((_,reject)=>{
      searchStarted(signal);
      if(signal)signal.addEventListener("abort",()=>reject(new DOMException("Aborted","AbortError")),{once:true});
    });
    const cancelling=doInstantSearch("cancel-test",false,"hunter");
    const abortSignal=await onSearchStarted;
    ok(document.getElementById("queryLoadingText").textContent.includes("最多分页拉取 5 页")&&!document.getElementById("cancelPreviewBtn").hidden,"cancel btn shown");
    cancelInstantSearch();
    await cancelling;
    holdSearch=null;
    ok(abortSignal&&abortSignal.aborted&&document.getElementById("queryLoading").hidden&&document.getElementById("queryFeedback").textContent.includes("已取消"),"cancel aborts hunter fetch");
    change("instantHunterSize","10");

    setInstantProvider("aggregate");
    ok(hunterPreviewEls.every(el=>!el.hidden),"hunter range visible on aggregate");
    ok(!preview.data&&preview.sortColumn===null,"clear");
    setInstantSyntax("hunter");
    ok(mapQueryField("domain")==="domain.suffix"&&mapQueryField("domain",true)==="domain"&&mapQueryField("url")==="domain","aggregate hunter mapping");
    setInstantSyntax("fofa");
    ok(mapQueryField("domain")==="domain"&&mapQueryField("domain",true)==="host"&&mapQueryField("url")==="host"&&mapQueryField("status_code")==="status_code","aggregate fofa mapping");
    const agg={provider:"aggregate",columns:["source","ip","port"],
      sources:{fofa:{total:111,returned:2},hunter:{total:222,returned:2}},
      results:["Hunter","FOFA","FOFA / Hunter"].map((source,i)=>({source,ip:"192.0.2."+(i+1),port:i+10}))};
    applyInstantResults(agg,false);
    document.querySelector('[data-source-filter="both"]').click();
    ok(preview.view.length===1&&preview.view[0].port===12,"source filter");
    ok(document.querySelector("#resultsTable tbody .src-cell").title==="FOFA / Hunter","source cell");
    addExclusion("port","12");
    ok(!preview.view.length&&document.getElementById("emptyState").style.display==="block","empty view");
    removeExclusion(0);
    exportPreview("csv");
    ok(out.includes("FOFA / Hunter")&&!out.includes("192.0.2.1,"),"csv filter");
    toggleSourceFilter("both");
    ok(preview.view.length===3&&metrics().includes("111")&&metrics().includes("222"),"restore");
    switchMode("batch");switchMode("instant");
    ok(preview.view.length===3&&document.getElementById("resultsArea").style.display==="block","mode");

    setInstantProvider("fofa");setInstantSyntax("fofa");
    ok(hunterPreviewEls.every(el=>el.hidden),"hunter range hidden back on fofa");
    ok(mapQueryField("domain")==="domain"&&mapQueryField("product_category")==="category"&&mapQueryField("link")==="host"&&!mapQueryField("lastupdatetime"),"fofa native");
    setInstantSyntax("hunter");
    ok(mapQueryField("domain")==="domain.suffix"&&mapQueryField("url")==="domain"&&mapQueryField("jarm")==="tls-jarm.hash"&&mapQueryField("cname")==="cname_target"&&!mapQueryField("product"),"fofa cross");
    ok(!preview.sourceFilter&&!preview.excluded.length&&!preview.data,"state reset");
    ok(buildUrl("example.test","","8443")==="https://example.test:8443","https fallback");
    ok(buildUrl("example.test","https",443)==="https://example.test","default port");
    const many=Array.from({length:1000},(_,i)=>({title:"row"+i,port:i===0?1:2}));
    applyInstantResults({provider:"fofa",columns:["title","port"],total:1000,results:many},false);
    const cells=()=>Array.from(document.querySelectorAll("#resultsTable tbody tr:not(.vs-spacer) td:first-child"));
    ok(cells().length<1000&&cells()[0].title==="row0","initial virtual window");
    const box=getScrollBox();
    box.scrollTop=box.scrollHeight;
    previewTable.resize();
    ok(cells().at(-1).title==="row999","scroll to bottom");
    addExclusion("port","2");
    ok(cells().length===1&&cells()[0].title==="row0","shrink while scrolled");
    change("fitToWindow",false);
    ok(document.querySelector("#resultsTable col").style.width.endsWith("px"),"fixed width");
    clearResults();
    applyInstantResults({provider:"fofa",columns:["title"],results:[many[1]]},false);
    ok(cells()[0].title==="row1"&&document.querySelector("#resultsTable col").style.width.endsWith("px"),"layout reset");
    change("fitToWindow",true);
    ok(document.querySelector("#resultsTable col").style.width.endsWith("%"),"fit width");
    ok(accountSession.fofa.id===initialAccount&&sessionStorage.getItem(accountSession.fofa.storageKey)===initialAccount,"keep tab selection");
    ok(!errors.length,errors.join(","));
    report.textContent="PASS "+count+" checks, "+searches+" mock search, account "+accountSession.fofa.id;
  }catch(error){report.textContent="FAIL after "+count+" checks: "+error.stack+" "+errors.join(",")}
  document.title=report.textContent;
});
</script>"""
    page = fofatoto.render_web_html()
    return page.replace("<script>", mocks + "\n<script>", 1).replace("</body>", checks + "\n</body>")


def _serve_browser_checks() -> None:
    """可选的浏览器回归入口。仅向本机提供模拟页面，不运行应用服务。"""
    import http.server

    page = _browser_check_html().encode("utf-8")

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(page)

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        server.timeout = 1
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            server.handle_request()


if __name__ == "__main__":
    if sys.argv[1:] == ["--browser"]:
        _serve_browser_checks()
    else:
        unittest.main()
