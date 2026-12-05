# AGENTS.md

Guidance for agents working in this repository.

## Project overview

`fofatoto` is a single-file, zero-dependency Python tool for querying the FOFA network-space search engine. CLI + built-in local Web UI, bulk export, batch queries, field customization, dedup, icon-hash same-icon lookup (`--icon`), multi-format output (CSV/JSON/TXT). Compiled to native binaries via Nuitka.

**No third-party dependencies** — stdlib only. `pyproject.toml` declares `dependencies = []`. Requires Python ≥ 3.11.

## Commands

```bash
# Syntax check and run the stdlib test suite (no live FOFA calls)
python -m py_compile fofatoto.py
python -m unittest test_fofatoto -v

# Run CLI
python fofatoto.py "domain=baidu.com" -l 10

# Run Web UI (auto-opens browser unless --host given; default listen 127.0.0.1, probes port from 17380)
python fofatoto.py -w

# Build binary (nuitka + zstandard: venv, or pip install --break-system-packages on externally managed Python; Linux also needs gcc, python3-dev, patchelf)
# Linux / macOS. Windows omits --static-libpython=yes. Same flags as CI.
python -m nuitka --onefile --lto=yes --static-libpython=yes --remove-output \
  --assume-yes-for-downloads --python-flag=no_site,no_docstrings \
  --noinclude-default-mode=nofollow \
  --output-dir=dist --output-filename=fofatoto fofatoto.py
```

Tests live in `test_fofatoto.py` (repo root, stdlib `unittest` only — the zero-dependency rule applies to tests too; FOFA API calls are mocked via `urllib.request.urlopen` patching, never hit the network). There is no linter or formatter config. CI runs `py_compile` + tests before every build.

## Architecture

Application code lives in `fofatoto.py` and tests live in `test_fofatoto.py`. Keep the script self-contained for Nuitka builds.

`config.toml` or legacy `config.json` → `ConfigManager` → selected `FofaClient` → `FofaResult` → `Exporter` (CSV/JSON/TXT).

**Key components**

| Component | Notes |
|-----------|-------|
| `APP_VERSION`, `DEFAULT_CONFIG_TOML`, `LEGACY_CONFIG_JSON`, `DEFAULT_FIELDS` | The configuration templates supply new files and the Web setup screen. Both include the optional Web login setting, disabled by default. |
| `WEB_FIELD_CATEGORIES`, `WEB_HTML_TEMPLATE` | **The entire Web UI is an inline HTML/CSS/JS string** with `__APP_VERSION__`, `__GITHUB_URL__`, `__FIELD_CATEGORIES_JSON__`, `__DEFAULT_FIELDS_JSON__` placeholders substituted by `render_web_html()`; field-selector categories live in `WEB_FIELD_CATEGORIES` and are injected into the template |
| Browser preview cache | `doInstantSearch` uses IndexedDB `fofatoto_preview_cache` / `queries`. The key covers the trimmed query, ordered fields, size, full flag and `_preview_cache_scope(base_url, key)`. Entries expire after 24 hours with limits of 50 entries, 50 MiB total and 5 MiB per entry (UTF-8 payload and key). A metadata index supports expiry and LRU eviction. Clearing or toggling the cache invalidates earlier writes. Deep and batch exports use temporary files with `Cache-Control: no-store`. |
| `ConfigManager` and `_ConfigSnapshot` | `snapshot()` binds accounts, diagnostics and Web login settings under one lock. The file cache key includes the path, device, inode, modification time and size. Failed reads are retried. A read error preserves the last successfully loaded configuration and blocks Web access when there is no previous valid read. An instance ID and ordered revision let the browser accept current responses across service restarts. |
| Update check | `fetch_latest_release` hits GitHub Releases; `announce_update` for CLI/Web startup; `snapshot_update` backs `GET /api/update`. Success cached 12h, failure 1h, in `.fofatoto_update.json` next to the executable (path via `_app_config_dir()`). `--no-update-check` / `FOFATOTO_NO_UPDATE_CHECK=1` disables it |
| `FofaResult` dataclass | 28 FOFA fields; `_extra` dict captures unknown API fields |
| `ALL_FIELD_NAMES` / `KNOWN_FIELDS` / `CUSTOM_FIELDS` | **Single source of truth for the field list**, derived from `FofaResult`; `_validate_web_field_categories()` runs at import and fails fast if web categories drift from the field set. To add a FOFA field: extend `FofaResult` + categorize in `WEB_FIELD_CATEGORIES` (both in this file) |
| 进度事件常量 | `EVENT_*` names shared by the producer (`search_all_efficient`) and all three consumers (console callback, web export/batch callbacks) — don't spell event names as bare strings |
| Icon 提取与 icon_hash | `IconExtractError`, `_murmur3_32` (pure-Python MurmurHash3 x86_32 — keep zero-dependency), `favicon_hash` (Shodan/FOFA convention: mmh3 of newline-wrapped base64), `build_icon_query`, `_IconLinkParser`, `_fetch_url`. Icon fetch allows only `http`/`https` on the initial URL and every redirect hop; resolves the host before each connect and refuses non-global addresses (loopback, private, link-local, reserved, unspecified, multicast, and `not is_global`, including `169.254.169.254` and IPv6 equivalents, plus 6to4 / Teredo / NAT64). Connects to the checked IP (no second DNS lookup) and ignores `HTTP(S)_PROXY`. TLS certificates and hostnames are verified. CLI `--icon` and `POST /api/icon` only see `图标抓取失败` for every fetch failure — blocked address, timeout, refusal, HTTP status, empty body, HTML parse failure, no usable icon, a non-http(s) initial URL, and a body over either size cap — with no final or redirect URL in the message. stderr logs scheme, host, port, and a reason label. `resolve_icon` (targets: URL / local file / raw hash), `resolve_icon_cached` (backs Web `/api/icon`, `allow_file=False`; HTML 2MB / icon 5MB caps unchanged) |
| `FofaClient` | `search()` for ≤10000 single-request; `search_all_efficient()` for deep export via `before` time-cursor; both take `cancel_check` so Web UI cancel interrupts rate-limit/retry sleeps (`_sleep_interruptible`); progress events are emitted with the `EVENT_*` constants; every successful `search()` feeds the local quota ledger via `_note_quota_used` (see 账户信息缓存 row) |
| `build_url`, `dedup_results` | URL assembly from host/port/protocol; dedup by field tuple, including `_extra` custom fields |
| `Exporter` | `export_csv`/`export_json`/`export_txt`; field filtering, `_extra` handling; default columns = `ALL_FIELD_NAMES`. CSV/JSON stream row-by-row via `_iter_dict_data` — never materialize the full dict list; JSON output is byte-identical to `json.dumps(list, indent=2)`; `_extra` dynamic columns are ordered by first appearance |
| Export task system + web access log | `ExportTask` + `_export_tasks` dict; background TTL cleanup thread `start_export_cleanup_timer` (60s interval, TTL anchored to `finished_at`); terminal transitions go through `_finish_export_task`; task threads spawn via `_start_export_thread`, which finishes the task as error if `thread.start()` fails (no ghost running tasks); `_has_running_export_task()` (caller must hold `_export_lock`) is checked and the task registered in one critical section in `/api/export` & `/api/batch`; cancel flips `cancelled`/`discard` and raises `KeyboardInterrupt`; web export files go through `_write_web_exports`; `_redact_sensitive`, `_request_body_length` and the aligned `[web]` access-log helpers live here too |
| 账户信息缓存与本地计次 | `_account_info_states` holds a separate `_AccountInfo` for each credential scope. The first account lookup is synchronous. Stale entries refresh in the background when no export is running, with at most one refresh per scope. Success is cached for ten minutes and failures back off for one minute. `pending_refresh` tells the browser to poll again. Local usage estimates apply to dedicated relay account APIs. Standard APIs supply the displayed balances for both official and relay URLs. |
| Web 访问鉴权 | `generate_web_auth_token` and `verify_web_auth_token` sign and verify the issue time with HMAC-SHA256 and the configured secret. `WEB_AUTH_TOKEN_TTL` is 30 days. Rotating the secret revokes existing cookies. `WEB_LOGIN_HTML` is served verbatim. `_login_cooldown_remaining` enforces a global 60-second cooldown after five failures in a 60-second window. Throttled requests return 429 immediately and a successful login resets the counter. |
| `FofaWebHandler` | `_dispatch_request` uses a configuration snapshot for authentication and account selection, then invokes a method named in `_GET_ROUTES` or `_POST_ROUTES`. Login and logout are exempt. A protected request without a cookie receives the login page at `/` or a 401 API response. Manual `GET /api/config?reload=1` verifies access both before and after the forced read. `_require_client` binds searches and submitted tasks to the selected credentials. `_send_file` streams downloads in 64 KiB chunks. Batch targets pass through `normalize_batch_targets` before expansion. Access logs record auth attempts and report disconnects once, omitting routine progress polls and browser probes. |
| `FofaWebServer` | Binds `--host` address (default `127.0.0.1`), auto-probes port from 17380; explicit `--host` disables browser auto-open. Startup prints auth status (enabled → key source hint; enabled without secret → yellow warning) and keeps the non-loopback warning only when auth is not effectively active. Helpers above it: `_find_available_port`, `_open_browser` (WSL/SSH/headless handling), `_lan_ips`. Calls `announce_update(blocking=False)` after the startup banner |
| `main()` | argparse; first switches non-TTY stdout to line buffering (docker logs / 重定向下横幅与启动信息即时落盘); web mode when `--web` or no query + no batch file + no `-c`/`--check` + no `--icon`; CLI calls `announce_update(blocking=True)` after the banner unless `--no-update-check` |
| `build_parser`, `handle_single_mode`, `handle_batch_mode`, `handle_icon_mode`, `normalize_batch_targets`, `load_batch_targets`, `run_batch_search`, `export_results` | CLI path: parse args, run single / batch / icon mode, load the batch file, run the batch, write the export. `normalize_batch_targets` trims lines and drops blanks and `#` comments for both the CLI file and Web `/api/batch` |

**Time-cursor strategy (`search_all_efficient`):** probe with `size=1` → loop querying `before` in windows of at most 10000 rows (1000-row tail floor when the target is above 10000); wrap the original query in parentheses before appending `&& before=...` so every `||` branch is constrained. The next cursor is `min(lastupdatetime) - 1s` → dedup by host → stop when a page is short of the requested size, the fill/max target is met, or the batch has no parseable `lastupdatetime`. A cursor that does not move strictly earlier stops the export with `partial=True` and an `EVENT_ERROR_PARTIAL` event. When the probed total is greater than 0, the target after the fill/max math is at least 1 (`int(1 * 0.8)` no longer skips the fetch).

**Web export completion:** `_finish_export_task` checks cancellation under the same lock as the terminal transition. Cancelled tasks that keep results become partial. Discarded exports and cancelled exports with no results become errors and their generated files are deleted. `_write_web_exports` reserves each output path before writing and cleans up its own files on failure. Batch cancellation and normal completion share the same write path inside the exception handler's scope, and batch `partial` includes every completed child query's `SearchStats.partial`. `_read_body` accepts only JSON objects (including for login).

## Editing the Web UI

The Web UI HTML, CSS and JavaScript live in the single raw string literal `WEB_HTML_TEMPLATE`.

- **No syntax highlighting or editor support** — validate JS by running `py_compile` then testing in browser.
- Keep CSS, JavaScript and fallback icons inline. Account avatars may use an image URL supplied by the account API.
- **Placeholders** `__APP_VERSION__` / `__GITHUB_URL__` / `__FIELD_CATEGORIES_JSON__` / `__DEFAULT_FIELDS_JSON__` are replaced by `render_web_html()` — don't use double-underscore IDs elsewhere in the template (collision risk). The update-badge script intentionally contains `__GITHUB_URL__/releases/` so the link prefix stays tied to `GITHUB_URL`. The separate `WEB_LOGIN_HTML` login page deliberately uses **no placeholders** it is served verbatim.
- **All `onclick` handlers use `&quot;`** for quotes inside the Python string, not escaped single quotes.
- Frontend state lives in JS module-level vars (`currentMode`, `currentResults`, `currentTotal`, `instantSearchRequestId`, `excludedFilters`, `exportPollTimer`, etc.) — there is no framework. `currentTotal` is the FOFA total from the search payload; sort and exclude re-render with it instead of `currentResults.length`. Instant-search responses and errors update the result area only when their request ID is current. Successful searches (including superseded responses) and terminal export/batch polls refresh the cached account display.
- Browser query cache stores only successful instant-preview payloads (including zero rows). Settings allow disabling/clearing it; clear preserves the current table, query history, and cumulative hit statistics. `重新查询` appears only after a cache hit, immediately after `缓存已命中，命中率 xx%`; it removes the matching entry and bypasses lookup, then hides. Hits / ordinary cache lookups are persisted in localStorage `fofa_preview_cache_stats`, displayed in settings, and rounded to one decimal at most. Forced refreshes, disabled-cache queries, and superseded lookups do not affect the statistics. The scope in a successful `/api/search` payload belongs to its actual query client, so a config change after `/api/config` does not save results under the wrong account. Oversized entries or unavailable storage leave query results visible. IndexedDB is scoped to the browser origin; a different Web port has a separate cache.
- `sessionStorage` remembers the account selection per tab. A completed `pendingPreview` stays in memory while the frontend retries local configuration verification. Display and cache it only for matching credentials and the current request.
- **Keep the pending-query box in its original position below the results area.** `queryLoading` shows the blue `查询中...` box only during instant queries and hides when they finish. `showMessage` routes `info` to this box and errors to plain-text `queryFeedback` next to the query input; `clearMessage` hides both. Do not put cache-clear or other success notifications in the bottom query box. Cache clear is silent and only updates the settings summary; it preserves cumulative hits and lookup counts.

`_AccountInfo.rows` counts returned rows for the dedicated relay's total-balance estimate. `_AccountInfo.queries` counts successful searches for its daily estimate, including probes and zero-row successes. `_fetch_account_info` records both marks on success. An in-flight search that finishes after an account switch is still counted against its own credentials. `SearchStats.total_quota_used` includes the probe during deep searches. Web batch progress sums quota across targets.

## Config and secrets

- `ConfigManager` selects `config.toml` next to the script or executable, falling back to an existing `config.json`. A fresh install creates TOML. `--config FILE` selects an explicit path relative to the working directory. Hot reload follows the file chosen at startup. Nuitka onefile uses `NUITKA_ONEFILE_DIRECTORY` for the executable directory. `NUITKA_ONEFILE_PARENT` holds a process ID.
- `config.example.toml` shows `[[accounts]]`, optional `name`, `default_account` and `[web_auth]`. `config.example.json` documents the released single-account format with top-level `url` and `key`. Loading existing files preserves their contents and permissions.
- **Never commit real API keys.** A real key leaked into Git history previously. Before committing, check the index for `config.toml`, `config.json`, and their local backups.
- Removing or mistyping active Web login settings during a hot reload preserves the current settings and reports the issue. Set `web_auth.enabled` to `false` to disable login. When login is enabled, an explicitly empty secret locks access until the file is corrected.

## Version sync

`APP_VERSION` in `fofatoto.py` is the source of truth for the current project version, including an explicitly prepared release. If a version entry is prepared but not yet published, add related changes to its existing categories in `CHANGELOG.md`; use `## Unreleased` only when there is no prepared release entry. Never invent a version number for unpublished work. When preparing a release: pick the version, rename the heading to `## vX.Y.Z - YYYY-MM-DD`, and update all three together:
- `APP_VERSION` in fofatoto.py
- `pyproject.toml` `version` field
- `uv.lock` package version

## Branch and changelog rules

- **Always work on `main`.** Do not create or switch branches.
- **Keep `CHANGELOG.md` updated.** Release-log style: version headings (`## vX.Y.Z - YYYY-MM-DD`), categorized changes (新增/修复/优化/文档/其他).
- Don't bump the version number for every minor edit — batch related changes into one version entry.

## CI/CD

`.github/workflows/build.yml` triggers on tag push (`v*`) or manual dispatch:
- `check` job runs first: `py_compile` + `test_fofatoto` unittest suite (asserts `APP_VERSION` = `pyproject.toml` = `uv.lock`); on tag pushes it also verifies the tag matches `v$APP_VERSION`. All build jobs `needs: check`.
- Windows amd64; Linux amd64 (`ubuntu-latest`) and arm64 (`ubuntu-24.04-arm`), both inside a Debian bookworm container so the image follows the runner architecture; macOS arm64 only (Apple Silicon / M 系列, `macos-latest`, job asserts `platform.machine()=="arm64"`)
- All built via Nuitka `--onefile --lto=yes`
- Release job runs only on tag push (`v*`). It attaches GitHub Release assets named `fofatoto.exe`, `fofatoto`, `fofatoto_arm64`, and `fofatoto_mac_arm64`. Manual dispatch still builds and uploads Actions artifacts (`fofatoto-windows_amd64`, `fofatoto-linux_amd64`, `fofatoto-linux_arm64`, `fofatoto-macos_arm64`) and does not create a tag or Release assets.
