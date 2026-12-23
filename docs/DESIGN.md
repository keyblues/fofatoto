# fofatoto 架构与设计决策

本文面向维护者，初版依据 v1.12.3 的代码、测试和发布记录整理，仓库基线为 `f1994e5`。运行参数见 [README](../README.md)，开发命令和提交约定见 [AGENTS.md](../AGENTS.md)，版本沿革见 [CHANGELOG](../CHANGELOG.md)。

遇到看似异常的行为，先查下表。按符号名在 [fofatoto.py](../fofatoto.py) 和 [test_fofatoto.py](../test_fofatoto.py) 中定位实现和断言。**能复现某种行为，只能证明当前程序这样运行。** 判断是否为缺陷，还要核对当时的设计目的、输入条件和用户可见的约定。

## 决策索引

编号按首次记录分配，正文按维护场景排列。每行的状态适用于列出的决策，具体适用范围见正文。新增或调整决策时参阅[记录规则](#记录规则)，检查行为时参阅[回归检查](#回归检查)。

| 要改什么 | 相关决策 | 状态 |
| --- | --- | --- |
| [入口与交付](#入口与交付) | DEC-005 单文件和零依赖、DEC-032 CLI 与 Web 共享执行流程、DEC-034 进程内状态与锁 | 已确认 |
| [查询结果与错误](#查询结果与错误) | DEC-031 结果表示、错误分类和批量统计 | 已确认 |
| [配置与鉴权](#配置与鉴权) | DEC-006 请求快照、DEC-007 读取失败、DEC-008 登录设置 | 已确认 |
| [账号与凭据](#账号与凭据) | DEC-003 账号身份、DEC-010 标签页选择与刷新、DEC-009 后台任务绑定 | 已确认 |
| [平台数据与额度](#平台数据与额度) | DEC-001 额度单位、DEC-027 FOFA 响应校验、DEC-002 Hunter 空结果、DEC-033 API 请求头 | 已确认 |
| [FOFA 权限与费用](#fofa-权限与费用) | DEC-029 会员与字段权限、DEC-030 F 点阻断 | 已确认 |
| [语法与聚合](#语法与聚合) | DEC-015 返回列与查询字段映射、DEC-014 合并条件 | 已确认 |
| [预览与交互](#预览与交互) | DEC-035 预览数量、端口和图标配对规则、DEC-011 缓存身份、DEC-013 待复核结果、DEC-012 缓存操作、DEC-020 表格状态与界面反馈 | 已确认 |
| [结果与文件](#结果与文件) | DEC-017 数量上限与实际获取比例、DEC-016 两次去重、DEC-004 逐行写出 | 已确认 |
| [后台任务](#后台任务) | DEC-018 任务登记与取消、DEC-028 进度快照与轮询、DEC-019 下载窗口、DEC-026 临时文件隔离与旧版清理、DEC-036 按需生成下载格式 | 已确认 |
| [成品与兼容性](#成品与兼容性) | DEC-021 Nuitka 参数、DEC-022 输出编码 | 已确认 |
| [待确认的行为](#待确认的行为) | DEC-023 Hunter 非空短页、DEC-024 CLI 批量退出码、DEC-025 CSV 辅助列 | 待确认 |

## 入口与交付

### DEC-005 单文件和零依赖

程序和测试均使用 Python 3.11 及以上版本的标准库。源码可以直接运行，Nuitka 构建所需的工具仅在编译阶段使用。页面、样式、脚本和默认图标随主程序交付，运行时无需寻找额外的前端资源目录。

`main()` 根据参数分派入口。无查询、批量、账号检查和图标参数时默认启动本地 Web 服务。`--version` 在创建配置、检查更新之前退出。

| 路径 | 主要调用关系 | 结果归属 |
| --- | --- | --- |
| CLI 与 Web 账号检查 | `print_account_status` 或 `_AccountInfoCache._fetch` → `_read_account_status` → 客户端的 `get_usage` | CLI 打印账号信息，Web 管理独立的缓存和刷新 |
| CLI 单次、图标、批量 | `handle_single_mode` 或 `handle_batch_mode` → `_ExportPlan.execute` → `export_results` | CLI 在本地写文件，图标模式复用单次处理 |
| Web 即时预览 | `doInstantSearch` → 本地配置和缓存检查 → 未命中时进入 `_handle_search` 或 `_handle_aggregate_search` | 浏览器显示、筛选和导出当前视图 |
| Web 深度导出、批量 | `_submit_web_export` → 后台线程 → `_ExportPlan.execute` → `_complete_web_export` | 服务端为每个任务保留一份压缩快照，浏览器按任务编号和格式下载 |

CLI 的 Hunter 支持范围是账号检查。账号信息接口暂时不可用时，普通 FOFA 操作仍可继续。`--check` 本身以账号信息为结果，获取失败或没有可展示字段时返回失败，余额为零仍可成功。见 `AccountStatusDisplayTest` 和 `CliSmokeTest`。

Web 请求由 `_FofaHTTPServer` 交给 `FofaWebHandler`。路由表保存方法名，`_dispatch_request` 统一处理配置与访问校验。主页面由 `render_web_html()` 注入字段和版本等常量，登录页 `WEB_LOGIN_HTML` 原样返回。改模板时分别检查两页，见 `WebHtmlRenderTest` 和 `WebAuthLoginTemplateTest`。

### DEC-032 CLI 与 Web 共享执行流程

两端在入口解析各自的输入，再把每个目标的请求参数交给 `_ExportPlan`。用 `deep` 判断查询方式，由 `execute` 调用客户端。进度展示和文件命名留在入口。即时预览仍走 `_preview_search`，不参与后台导出。

| 入口 | 上限为 1 到 10000 | 不限条数或超过 10000 |
| --- | --- | --- |
| CLI 单次、图标、CLI 与 Web 批量 | 单次请求 | 深度查询 |
| Web 显式深度导出 | 深度查询 | 深度查询 |

Web 在受理任务时创建不可变的 `_ExportPlan`，随客户端一起交给后台线程。显式深度导出设置 `force_deep=True`，即使上限较小也保留按主机去重、探测计次和进度事件。目标计算见 DEC-017。

批量上限对每个目标分别生效。`_execute_batch` 按顺序处理目标，每次调用 `BatchResult.record` 后通知进度回调。遇到费用或权限阻断时立即退出循环，跳过目标间等待。调用方持有累计结果，Web 因取消中断时仍可选择保留文件。见 DEC-018、DEC-030 和 DEC-031。

以下差异保留原有兼容行为。

- CLI 批量逐项目标报告异常并继续。Web 批量可继续处理普通 API 错误，其他意外异常会结束任务。两端均保留已定义的阻断规则。CLI 退出码见 DEC-024。
- `_read_account_status` 统一过滤展示字段并脱敏。CLI 检查要求至少一个可展示字段，Web 缓存仍区分接口调用成功和失败。
- CLI 通过 `Exporter.write` 写出用户选择的文件，无结果时跳过写文件。Web 按需转换快照，正常完成时可下载空结果。两端共用逐行写出逻辑（DEC-036）。

回归见 `SharedExportTest`、`BatchPerTargetLimitTest`、`ExporterTest`、`AccountStatusDisplayTest` 和 `AccountInfoCacheTest`。

### DEC-034 各管理对象分别持有进程内状态和锁

CLI 和 Web 共享进程内的 `_update_checker` 与 `_account_cache`。两者的有效期、并发规则和数据范围不同，分别持有各自的锁。网络请求、磁盘读写和线程启动都在锁外执行。

- `_UpdateChecker` 管理禁用标志、内存结果、后台线程和是否打印通知。Web 启动提示与页面轮询复用在途检查，线程启动失败后可重试。内存与磁盘共用有效期判断，成功保留 12 小时，失败保留 1 小时。慢磁盘读取不能覆盖其间完成的检查。
- `_AccountInfoCache` 按平台、接口地址和凭据划分状态。Web 处理器传入当前是否空闲，缓存负责决定何时刷新和返回哪些本地估计值（DEC-001）。同一凭据的客户端共享同一个 `_FofaBudget`，预算对象自行加锁保护预留、结算和阻断（DEC-030）。切换界面账号不清空保护状态。

Web 服务还共享以下对象，各自独立加锁。

- `_ExportTaskManager` 管理任务登记、进度快照、取消、完成及文件过期清理（DEC-018、DEC-028、DEC-019）。
- `_IconCache` 以目标、是否允许代理和代理地址为键，按插入顺序保留最多 64 项。抓取在锁外执行，失败和原始图标字节不进缓存。并发请求在写入时复查同一个键，避免重复淘汰。调用方拿到副本。
- `_LoginThrottle` 管理登录失败窗口（DEC-008）。`_WebAccessLog` 按来源和状态码合并短时间内重复的成功首页访问，串行写出日志。

测试按用例替换实例，后台刷新绑定启动时的实例。见 `UpdateCheckTest`、`AccountInfoCacheTest`、`FofaBudgetTest`、`IconCacheTest` 和 `WebAccessLogTest`。

## 查询结果与错误

### DEC-031 单源与聚合共用结果模型，批量按错误类别决定是否停止

一次查询可能成功返回零条，也可能返回了部分可用记录后才失败。判断结果时先看是否取得有效统计，再看 `partial`。只检查行数或错误文字会混淆这些情况。

| 场景 | 内部表示 | 对外约定 |
| --- | --- | --- |
| 完整结果，包括零条 | `PreviewResult.stats` 有值 | 单源成功，聚合来源保留真实总量，零条仍算一次成功 |
| 部分完成 | 有统计且 `partial=True`，可以没有错误文案 | 保留记录和额度。单源有提示时使用 `partial_error`，聚合有提示时写入对应来源的 `error`。跳过缓存 |
| 来源失败 | `PreviewResult.error` 有值，统计为空 | 单源返回 `success=false`。聚合中该来源的 `total` 为 `null`，`returned` 为 0。双源都失败时仍保留 `data.sources` |

`SearchStats` 保留 FOFA 的 `FofaResult` 和 Hunter 的原生字典。`_preview_search` 在 Web 预览处转换 FOFA 行，避免改动导出对象，Hunter 嵌套数组保持原样。`single_payload` 与 `source_payload` 共用额度字段，保留真实的零积分。单源有记录但不能计算 IP 数时，`unique_ips` 仍为 `null`。

`QueryError.capture` 按异常类型分类，在传递前用对应的账号密钥及 Web 访问密钥脱敏。错误对象只保存 `ErrorKind` 和提示文字。新增有错误原因的部分结果使用 `SearchStats.mark_partial`。兼容旧调用方时，只有缺少类别的旧 `partial_error` 才按来源解释，FOFA 沿用阻断语义，Hunter 沿用平台错误语义。

`BatchResult.record` 汇总 CLI 与 Web 各目标的完成数、失败数、可用记录与配额。普通 API 失败计入失败数。遇到 `BLOCKED` 时保留已返回的记录并停止后续目标，见 DEC-030。用户取消仍由 DEC-018 的流程处理。CLI 退出码沿用 DEC-024 的现状。

回归见 `QueryModelTest`、`PreviewCacheContractTest` 和 `BatchPerTargetLimitTest`。变更时分别检查完整成功、零结果、无文案的部分完成、有错误的部分完成和双源失败。

## 配置与鉴权

### DEC-006 同一请求使用同一份配置快照

用户可以在服务运行中保存配置。若鉴权与取得客户端分别读盘，文件恰好在两次读取间变化，同一请求就可能使用两套配置。

`ConfigManager.snapshot()` 在加载锁内读取配置并生成 `_ConfigSnapshot`。`_dispatch_request` 把它放在 `_request_config` 中，鉴权、账号选择和聚合的两个来源共用这份快照。手动强制重读是显式例外，重读前后都要验证访问权限。

浏览器按 `config_instance` 区分服务实例，在同一实例内按 `config_revision` 比较读取顺序。每次取快照都会更新序号，即使文件内容没有变化。跨实例直接比较序号会让重启后的有效响应被旧页面忽略。

回归依据包括 `test_search_uses_the_config_that_authorized_its_request`、`test_manual_reload_rechecks_permission_using_the_reloaded_secret` 和 `test_config_revisions_identify_the_server_after_its_clock_restarts`。

### DEC-007 读取失败与明确移除账号分开处理

启动时确定配置路径。显式指定的文件优先，默认先看 TOML，缺少 TOML 时才考虑已有的旧版 JSON。服务运行中始终跟踪选中的文件，避免一次保存失败意外切换到另一套凭据。

| 情况 | 预期行为 |
| --- | --- |
| 首次启动就无法读取或解析 | 没有可用的旧快照，Web 提示配置错误 |
| 已成功加载，后来文件缺失或语法损坏 | 报告问题，继续使用上一次成功读取的配置 |
| 文件合法，部分账号字段有误 | 报告对应位置，保留其他有效账号 |
| 文件合法，用户注释了所有账号 | 清空可用账号，停止使用之前的凭据 |

`_reload` 记录读盘前的文件身份、修改时间和大小。文件身份帮助识别保留时间与大小的原子替换。读盘期间发生的新保存交给下次检查。见 `ConfigFileOptionTest`、`test_atomic_replacement_with_same_metadata_is_reloaded` 和 `test_commenting_out_all_accounts_drops_the_last_working_credentials`。

### DEC-008 已生效的登录设置需要显式关闭

编辑账号时可能误删登录段。已经启用登录的服务遇到遗漏或无效的登录设置时，保留原设置并报告问题。以下三种编辑含义不同。

| 编辑操作 | 已启用登录的服务如何响应 |
| --- | --- |
| 仍启用登录，但遗漏 `secret` | 沿用原密钥并提示 |
| 仍启用登录，明确写入 `secret = ""` | 暂时锁定登录，等待补充密钥 |
| 明确配置 `enabled = false` | 关闭登录 |

所有客户端共用一个登录失败窗口。60 秒内累计 5 次失败后，后续请求在窗口限制生效时快速返回 429。登记失败时在锁内再次检查，防止并发请求超出上限。成功登录重置记录。见 `WebAuthLoginRateLimitTest`。

登录凭证由当前密钥验证，轮换密钥会让旧凭证失效。登录和登出是鉴权流程本身，普通配置读取和本地语法转换仍需经过访问校验。错误、账号显示和日志中的敏感值要脱敏。见 `WebAuthConfigTest`、`WebAuthGateTest`、`WebAuthHandlerRouteTest` 和 `RedactTest`。

## 账号与凭据

### DEC-003 账号选择和凭据范围各有用途

`_index_accounts` 生成浏览器选择账号用的 ID。`_preview_cache_scope` 根据服务地址、密钥和平台形成凭据标识。前者回答“用户选了哪个配置项”，后者回答“哪些结果和额度属于同一套凭据”。

| 变化 | 选择与缓存应如何变化 |
| --- | --- |
| 具名账号调整顺序 | 按名称保留选择 |
| 具名账号同名换密钥或服务地址 | 保留账号选择，刷新资料，清除旧预览，按新凭据查缓存 |
| 未命名账号调整顺序 | 按凭据识别，相同凭据的重复项再用出现次序区分 |
| 所选账号被删除或改名 | 提示重新选择，显式无效的选择不能悄悄使用默认账号 |

回归依据见 `PreviewCacheContractTest`，尤其是 `test_reorder_preserves_explicit_selection_and_rename_invalidates_it` 和 `test_multiple_unnamed_accounts_follow_credentials_on_reload`。

### DEC-010 标签页独立选择两个平台的账号

`createAccountSession` 集中管理配置版本、账号资料和轮询计时器。页面隐藏时暂停定期检查，恢复可见时立即复核配置。`accountSession.selections` 分别保存 FOFA 和 Hunter 的选择，通过 `sessionStorage` 在当前标签页内恢复。用户可以在不同标签页使用不同账号。仅配置 Hunter 时，即时预览可以直接使用 Hunter。聚合页分别检查两个来源，缺失的账号不能由其他账号代替。

页面显示的接口用户名跟随 `cache_scope`，防止同名账号轮换后沿用旧资料。改动 `accountSession.sync`、`chooseAccount` 或 `accountSession.loadInfo` 时，用两个标签页检查各自的选择，并模拟旧账号资料晚到。接口侧见 `test_aggregate_does_not_substitute_an_unselected_or_wrong_provider_account`。

### DEC-009 后台任务在服务端受理时绑定客户端

任务线程取得已选定的客户端。任务开始后切换账号或修改配置，不会让后续步骤改用新凭据。已取得的记录与本地计次仍归原账号。见 `test_export_and_batch_bind_client_before_config_hot_reload` 和 v1.11.0 发布记录。

这里有两个时间点。预览会核对页面随请求传入的 `account_scope` 或 `account_scopes`。后台任务按服务端受理时的快照选择客户端。现有测试保护的是**受理之后**的绑定。是否要求旧页面在**提交之前**重新确认同名换密钥，仍需单独确认产品期望。

## 平台数据与额度

### DEC-001 分开统计行数、请求次数和积分

`_account_cache.note_usage` 按凭据范围记账。`_AccountInfo` 在成功刷新余额时记录基准，`_account_cached_payload` 据此计算本地估计值。

| 量 | 单位 | 用途 |
| --- | --- | --- |
| `rows` 与 `quota_mark` | 返回的记录数 | 估算专用 FOFA 中转接口的总余额 |
| `queries` 与 `query_mark` | 成功请求次数 | 估算中转接口的今日剩余次数，判断 Hunter 是否需要刷新 |
| `SearchStats.total_quota_used` | 取决于平台和模式 | FOFA 单次按返回行数，深度导出计一次探测再加各批返回行数，Hunter 使用接口报告的消耗积分 |

例如，中转账号一次成功请求返回 3 条，另一次成功请求返回 0 条。总余额估算减少 3，今日剩余次数估算减少 2。失败后重试成功只计一次成功。FOFA 官方和 Hunter 保留接口提供的余额。Hunter 未报告积分时，不能仅凭统计字段的默认零值认定免费。

账号信息按凭据缓存。首次读取同步获取，同一范围最多一次刷新在途。成功通常缓存 10 分钟，失败退避 1 分钟。Hunter 将查询基准定在余额请求发出时，避免漏掉刷新期间完成的查询。前端看到 `pending_refresh` 后再读取。见 `AccountInfoCacheTest` 和 `test_empty_deep_target_includes_probe_quota`。

### DEC-027 FOFA 零结果需要明确的总量和记录列表

过去，`FofaClient.search` 将缺少的 `size` 和 `results` 分别补成 0 和空列表。这样一来，`{}` 也会计为一次成功查询，浏览器可能持续 24 小时显示错误的零结果。

客户端先处理平台明确返回的错误，再由 `_parse_search_results` 解析成功响应。总量须为非负整数，也接受十进制数字字符串。记录列表须为数组，保留字符串行和短行补空的兼容行为。只有整页解析成功后才调用 `_account_cache.note_usage`。

| FOFA 响应 | 本地成功计次 | Web 预览 |
| --- | --- | --- |
| `{}`、缺少任一必要字段或字段类型错误 | 不计 | 单源报错。聚合时若另一来源成功，保留其结果，标记部分完成 |
| `{"size": 0, "results": []}` | 一次，零行 | 正常零结果，可以缓存 |
| `{"size": 2, "results": []}` | 一次，零行 | 保留总量与空页，跳过预览缓存 |

计次只描述本地估算。实际扣费取决于服务商。回归见 `SearchUrlAndParseTest` 和 `test_malformed_fofa_preview_fails_and_aggregate_keeps_the_other_source`。

### DEC-002 Hunter 的命中总量与可见记录可以不同

`HunterClient.search` 保留原生字典，默认时间范围（`HUNTER_TIME_RANGE_DEFAULT = "1m"`，即一个月）不传 `start_time`/`end_time`（据 [Hunter API 文档](https://hunter.qianxin.com/home/helpCenter?r=5-1-2)，不传时默认查询最近一个月至当天）；选择半年（`6m`）或一年（`1y`）时，在分页循环前按北京时间（`UTC+8`）一次性计算 `YYYY-MM-DD` 起止日期（含首尾共 180 / 365 天，即回推 179 / 364 天），确保多页查询使用同一窗口。按 [Hunter 积分规则](https://hunter.qianxin.com/home/helpCenter?r=7-1)，免费积分不支持 API 调用，`/openApi/search` 一律扣除权益积分，不受查询时间范围影响（“超出近 30 天仅扣权益积分、未超出优先扣免费积分”仅适用于网页端页面查阅）。`HunterClient.search`、`HunterClient._get` 与 `_preview_search` 支持 `cancel_check`（Web 端经 `_client_disconnected` 监听客户端断开状态），可在多页拉取或限流退避期间经 `_sleep_interruptible` 及时停止后续页请求。`SearchStats` 携带总量、当前记录、部分完成状态和可选积分信息。多页响应累计已报告的消耗积分，保留最近一次有效的剩余积分文本。

| 输入 | 保留的语义 |
| --- | --- |
| 首次返回总量为零，`arr` 为空或 `null` | 正常零结果，可按缓存规则复用 |
| 首次返回总量大于零，`arr` 为空或 `null` | 保留命中数与积分，显示空表，预览不缓存 |
| 已有记录，下一页为空且仍未达到请求量与总量中的较小值 | 保留已有记录，标记部分完成，不缓存 |
| 后续页报错 | 保留已有记录和错误原因，标记部分完成 |
| 非空短页已经达到报告总量 | 正常结束。总量仍较大时见 DEC-023 |

不要仅根据空表推断账户权限、剩余积分或平台实际命中数。测试见 `test_hunter_preview_handles_null_arr_with_positive_total_and_reports_quota`、`test_aggregate_forwards_hunter_quota_and_accepts_null_arr_with_positive_total`、`test_hunter_multipage_pagination_and_partial_recovery`、`test_hunter_time_range_validation_and_date_window`、`test_hunter_search_and_preview_apply_time_range` 和 `test_hunter_search_and_handlers_stop_on_cancel_or_client_disconnect`。

### DEC-033 API 请求携带客户端标识

FOFA 前置的 Cloudflare 会以 HTTP 403 拒绝 `Python-urllib` 默认 `User-Agent`，即使密钥和网络正常。`_read_api_json`、`FofaClient.search` 与 `HunterClient._get` 统一通过 `_api_request` 构造 `urllib.request.Request`，发送 `Accept: application/json` 和 `User-Agent: fofatoto/<APP_VERSION>`。`FofaClient.search` 每次重试均重新构造 `_api_request`，非 200 HTTP 响应通过 `_http_error_detail` 复用 JSON 错误提取与重试判断，避免对不可重试的 4xx 错误重复请求。测试中的 `urlopen` mock 通过 `_outbound_url` 兼容 `Request` 对象，回归见 `ApiRequestHeadersTest` 与 `SearchRetryTest`。

## FOFA 权限与费用

### DEC-029 分开判断会员权限、查询条件与返回字段

[FOFA 会员页](https://fofa.info/vip)分别列出可用语法、可导出字段、请求次数及数据量。账号检查成功只能说明能读取账号信息。不能据此断言某个条件可用、某列可以返回，或这次请求不扣 F 点。

下表用于排查权限问题。等级编号参考 [FofaMap v2.0.2 会员表](https://github.com/asaotomo/FofaMap/blob/v2.0.2/core/membership.py#L34-L45)，订阅版本的字段与语法数量对照了 FOFA 会员页。编号是枚举值，不能按大小推断权限。表中数量描述可选范围，与每次允许取回的数据行数无关。

| `vip_level` | 参考身份 | 可选返回字段 | 查询语法 |
| --- | --- | --- | --- |
| 0 | 注册用户 | 参考目录列出 34 个基础字段，API 访问权需另核对 | 44 种 |
| 1、11 | 普通会员、订阅个人版 | 37 个 | 60 种 |
| 2、12 | 高级会员、订阅专业版 | 41 个 | 62 种 |
| 13 | 商业版 | 48 个 | 全部 |
| 5 | 企业版 | 全部 | 全部 |
| 22 | 教育账户 | 参考目录按个人版归类 | 按实际授权核对 |

对照 [FofaMap 返回字段目录](https://github.com/asaotomo/FofaMap/blob/v2.0.2/core/fields.py#L13-L58)和[查询语法目录](https://github.com/asaotomo/FofaMap/blob/v2.0.2/core/syntax.py)，本项目维护时需要检查以下边界。

- 默认九列都在参考目录的基础字段内。目录将 `cname`、`lastupdatetime`、`product`、`product_category` 列为专业版起可用。项目保留的 `version` 与目录中的 `product.version` 名称不同，未证实等价，不能自动改名。
- 深度导出会补入 `lastupdatetime`。参考目录把时间条件与时间返回列分在不同等级。用户没有勾选某列，实际请求仍可能需要该列。还应考虑去重辅助列和聚合字段映射。
- `url` 是本地合成列，检查返回字段时以 `_api_fields` 展开后的列为准。`_QUERY_FIELDS` 说明可以转换哪些条件，不能用作账号授权表。

以上为维护参考。没有将第三方目录写成强制授权表，避免误拦旧会员、教育账号、中转接口或新等级。以当前账号授权和 [FOFA API 说明](https://fofa.info/api/introd)为准。权限拒绝时保留用户选择，停止当前任务，不自动改写条件、删除字段或切换账号。

### DEC-030 以零 F 点消耗为目标，发现风险及时阻断

历史提交 `b143428` 为避免 F 点支出移除了旧翻页逻辑。保留这项约束。[FOFA 会员页](https://fofa.info/vip)说明免费额度用尽后可继续使用 F 点。[FofaMap 的费用记录](https://github.com/asaotomo/FofaMap/blob/v2.0.2/core/usage_receipt.py)也区分返回行数、平台报告的费用与未知费用。仅凭剩余额度、响应里缺少费用字段或余额暂时未变，都不能证明零扣费。

`FofaClient.search` 在每次尝试前检查 `_FofaBudget`。同一进程内，接口地址和密钥相同的客户端共享保护限额。额度来自已有的账号读取，不额外发起查询探测，也不修改 DEC-001 的展示和成功计次。

| 信号 | 处理 |
| --- | --- |
| 标准接口的 `remain_api_query`、`remain_api_data` | 分别按次数、行数检查。已知次数用尽或剩余行数不足以覆盖整次请求时，请求发出前阻断 |
| 专用中转的 `today_remaining`、`remain_api_query` | 分别按今日次数、剩余行数检查，不套用标准接口的同名字段含义 |
| 并发、超时与重试 | 锁内预留次数和行数，成功按实际返回行数结算。失败无法确认是否计费，保守保留本次用量，等账号信息刷新。查询期间返回的旧余额不能补回已用限额 |
| 明确的额度错误或 HTTP 402 | 停止当前任务和重试，阻止同凭据继续查询，直到读取到新的有效次数 |
| 明确的权限错误或 HTTP 401、403 | 停止本任务，不把某个条件或字段受限推断成整个账号永久不可用；HTTP 401/403 会保留状态码及脱敏后的服务端提示 |
| 响应的 `consumed_fpoint`、`required_fpoints` 或对应单复数变体为正 | 按费用风险处理，在本进程内阻断同凭据后续查询。正常余额刷新不会解除阻断。保留可用结果，提示核对账单，部分预览不缓存 |

阻断通过 `FofaQueryBlocked` 或带 `partial_error` 的部分结果传递。批量停止后续目标，聚合保留另一来源的可用结果。Hunter 积分规则不变。普通失败仍按原有规则处理。

**保证范围**　保护状态只存在当前进程内。缺失、`-1` 或无法识别的额度按未知处理，沿用账号接口暂时不可用时允许普通操作的兼容行为。已发出的请求、其他进程共享账号、计费延迟和未报告费用的接口均可能产生实际支出。验证本规则时只用模拟响应，禁止用真实扣费探测边界。

回归见 `FofaBudgetTest`、`test_budget_stop_ends_web_batch_and_preserves_partial_results`、`test_official_monthly_queries_are_not_decremented_by_result_rows`。

## 语法与聚合

### DEC-015 查询条件、返回字段和界面操作分别映射

同一个字段名在两个平台上可能表示不同层级的信息。以域名为例，FOFA 返回的主域名和 Hunter 返回的完整站点域名不能直接互换。维护时先确认要改的是哪一层。

| 层次 | 实现入口 | 需要保持的行为 |
| --- | --- | --- |
| 查询语法 | `_QUERY_FIELDS`、`_QueryConverter` | 原生语法透传。跨平台只转换可等价表达的条件，保留括号和字面量，失败时给出位置 |
| 返回列 | `FofaResult`、`HUNTER_FIELD_CATEGORIES`、`AGGREGATE_FIELD_MAP` | 按平台读取实际字段，再生成用于展示的列 |
| 界面操作 | `_web_query_fields`、`mapQueryField`、`applyQueryPick` | 依据当前输入语法处理拖拽和点选，聚合表的地名显示值可能需要反向转换 |

`_web_query_fields()` 为每个来源指定可用的列，按语义从 `_QUERY_FIELDS` 取两端的规范查询名，通过 `render_web_html()` 注入。输入别名只用于解析。拖拽字段拼条件时，`domain` 在三端均对应主域名（`domain` ↔ `domain.suffix`），`url`（及 FOFA `host`/`link`）对应主机名（`host` ↔ `domain`）；点选表格单元格加入查询（`mapQueryField(field, true)` 读取 `QUERY_FIELDS.pick`）时，Hunter 与聚合表中的 `domain` 列因展示完整站点域名而映射为主机名，避免把子域名填入主域名条件。聚合状态码取解析后的值，不能直接使用返回列映射里的原始响应头。Hunter 独有列（如 `web.tag`、`icp.is_exception`）与 FOFA 独有列（如 `product`、`category`）仅保留原生操作，仅返回字段（如 `is_risk_protocol`、`lastupdatetime`）不参与拖拽拼条件。新增转换规则（如 `is_domain`、`jarm` ↔ `tls-jarm.hash`、`cname` ↔ `cname_target`、`cert.sn` ↔ `cert.serial_number`、`cert.domain` ↔ `cert.subject.suffix`）不会自动开放未在 `_web_query_fields()` 中登记的跨语法拖拽列。见 `test_query_column_mapping_uses_canonical_syntax_and_preserves_native_exceptions`。

来源决定使用哪个平台，语法决定如何理解输入。手动切换语法保留原文，点击转换按钮才替换文本。聚合模式要求明确语法。编辑器允许的空占位符只用于编辑场景。

FOFA 图标值和 Hunter 图标值来自不同算法，跨平台转换依赖已知配对。Web 禁止读取本地文件。`_icon_proxy_policy` 按实际绑定地址确定代理策略，非回环监听即使启用登录或配置了代理也只能直连经校验的公网地址。初始请求和每次重定向都要检查，保留 TLS 验证和错误脱敏。见 `QueryConversionTest`、`ApiIconEndpointTest`、`IconFetchGuardTest` 和 `IconCacheTest`。

### DEC-014 聚合保留来源，谨慎合并

`_handle_aggregate_search` 在一个请求快照内分别处理两个来源。`_preview_search` 将 FOFA 的 `FofaResult` 和 Hunter 的字典转为预览行。`_aggregate_record` 归一化地址、地名、时间、标题和状态等字段，`_merge_aggregate_records` 负责合并。

- 主机、IP、端口、协议和传输层共同标识端点。同一 IP 上可以有多个站点，信息冲突或不足时分开保留。
- 合并后优先保留 FOFA 的已有值，空项由 Hunter 补充。来源列保留原始来源名称，界面可显示为「双源」。
- 两端各自报告命中总数。「双源」只表示本次可见记录中的重合数量，无法由两个平台的总量推算。
- 一个来源失败时保留另一方的结果和分源错误。两端均失败时返回失败，同时保留 `data.sources`，让界面能够分别解释原因。

回归依据见 `AggregateRecordsTest`、`test_aggregate_dispatches_both_accounts_concurrently_and_reports_separate_totals` 和 `test_aggregate_keeps_native_results_on_conversion_failure_and_redacts_upstream_errors`。

## 预览与交互

### DEC-035 预览数量、端口和图标配对规则由 Python 提供

`_preview_limits` 同时用于生成下拉选项和校验请求数量。FOFA 默认 100 条，上限 10000 条。Hunter 默认 10 条，上限 2000 条。聚合沿用 Hunter 默认值，取两端较小的上限。Hunter 的单页大小只决定分页和界面提示，不能用作预览总上限。见 `test_hunter_preview_limit_supports_up_to_2000`。

`render_web_html` 将单页大小、Hunter 默认时间范围（`HUNTER_TIME_RANGE_DEFAULT`）、缺省协议时采用 HTTPS 的端口和 HTTP(S) 默认端口注入 `WEB_RULES`，同时由 `HUNTER_TIME_RANGES` 和 `_normalize_hunter_time_range` 统一生成设置下拉选项并校验请求参数。`build_url` 与 `buildUrl` 共用端口值，分别处理各自输入的类型。见 `test_preview_options_and_url_rules_follow_backend_constants`。

`iconPairs` 从 `WEB_RULES.iconPairs` 读取配对数量上限和校验模式。本地恢复与新配对使用同一校验，MD5 统一转为小写。`_normalize_icon_pairs` 在服务端独立校验输入。修改模式时保持 Python 和 JavaScript 正则兼容。见 `test_icon_pair_limit_and_patterns_come_from_backend`。

### DEC-011 缓存跟随实际执行的语义

`doInstantSearch` 先读取本地 `/api/config`。它受登录保护，但无需请求平台账号信息。跨语法或聚合预览可经本地 `/api/query/convert` 计算目标语句。命中 IndexedDB 时跳过平台搜索接口，仍会核对本地配置。

`normalizeCacheQuery` 只在可以识别时归一化引号和空白，保留字面量。`resolvePreviewCacheKey` 和 `previewCacheKey` 将执行语句、凭据范围、字段顺序、数量、适用的数据范围及 Hunter 时间范围纳入缓存键（默认 `1m` 沿用既有版本格式，非默认 `6m`/`1y` 使用独立版本前缀避免碰撞）。聚合还绑定两个账号及各自的执行语句。无法得到规范化的转换结果时使用原始参数键，以免将未确认等价的条件混用。

入口检查见 `test_config_route_does_not_fetch_account_or_create_client`、`test_config_route_remains_behind_auth_gate` 和 `test_preview_does_not_use_rotated_credentials_for_an_inflight_selection`。缓存命中及跳过搜索请求需要在浏览器检查。

### DEC-013 收到结果后再核对账号

远端查询可能已经消耗额度。本地配置复核短暂失败时，`previewRequest.pending` 在当前页面内保留响应，下一次配置读取可继续核对。重新发起相同预览时也可以复用这份待核对的结果。

| 判断依据 | 防止的错误 |
| --- | --- |
| `previewRequest.id` 和待处理请求的身份 | 较早的响应覆盖新的查询 |
| 账号 ID 与 `cache_scope` | 同名换密钥或切换账号后展示旧数据 |
| `config_instance` 和 `config_revision` | 过时的配置响应覆盖较新选择 |
| `previewCache.generation` | 清空或切换缓存后，旧请求又把数据写回 |

复核请求须在收到结果后发起。改动 `accountSession.read`、`finishPendingPreview` 时，应分别模拟复核失败后恢复、切换账号、切换来源和清空缓存。参考 v1.11.0 的预览重试记录与提交 `95acb79`。

### DEC-012 清缓存、重新查询、删除历史是不同操作

| 存储位置 | 保存内容 | 清空预览缓存的影响 |
| --- | --- | --- |
| IndexedDB 的 `fofatoto_preview_cache` | 可复用的预览响应 | 删除记录 |
| 页面内存 | 当前表格、筛选条件 | 保留现有视图 |
| `localStorage` | 查询历史、累计命中统计、图标配对等 | 保留 |
| `sessionStorage` | 当前标签页的账号选择 | 保留 |

`createPreviewCache` 集中管理 IndexedDB 连接、清理计时器、命中统计和缓存开关。写入事务开始时及索引扫描完成后都要核对缓存版本。预览缓存保留 24 小时，最多 50 条、合计 50 MiB、单条 5 MiB。超限或浏览器存储不可用时仍展示可用响应。过期清理与按最近使用时间淘汰只扫描索引元数据，避免为清理而读取全部结果。

`canCachePreview` 在读取和写入时逐个检查来源。正常零结果可以缓存。部分完成、任一来源报告有匹配却没有记录的预览，以及后台导出文件都不进入该缓存。页面、接口与文件下载的 HTTP `no-store` 和应用主动管理的 IndexedDB 分属不同机制。

旧条目没有 `fofaValidated` 标记，无法区分合法零结果和 DEC-027 中的缺字段响应。单源或聚合中的 FOFA 总量和返回数都为正时，仍可复用旧条目。其他含 FOFA 的旧条目在下次主动查询时按未命中处理，成功后按新规则缓存。升级不会在后台发起查询或清空 Hunter 缓存。见 `test_preview_cache_checks_each_source_on_read_and_write`。

命中后才显示「重新查询」。点击后删除对应条目并跳过此次查缓存，主动刷新和关闭缓存时的请求不计入命中率。命中时不显示旧响应里的实时积分消耗。相关入口为 `previewCache.clear`、`previewCache.write` 和 `formatHunterQuotaNote`。下载响应见 `test_download_does_not_enter_browser_http_cache`。

### DEC-020 区分查询反馈、统计和表格操作

蓝色 `queryLoading` 保留在结果区下方，仅在即时查询期间出现，Hunter 超过单页上限时提示最多预计拉取页数，并提供「停止查询」按钮通过 `AbortController` 中止连接（服务端 `_preview_cancel_check` / `_client_disconnected` 检测到断开后即停止后续分页，前端同步触发 Hunter 余额刷新）。查询错误与取消提示在输入框旁的 `queryFeedback` 显示纯文本。清缓存只更新相关状态，复制和预览导出反馈显示在表格工具栏。

`createPreviewState` 统一初始化和重置表格。`preview.data` 保存原始响应，`preview.rows` 只复制行引用供排序，`preview.view` 是表格、复制和导出共用的可见行。清表不会丢弃等待复核的响应。切换来源、语法或离开即时模式时由 `invalidatePreviewRequest` 作废旧请求（DEC-013）。

排序保留平台命中数和已知的独立 IP 数。来源筛选和「不看」改变可见行，独立 IP 随视图重新统计。无法统计时显示「—」，空表显示零。Hunter 实时积分提示在重绘时保留，命中缓存时隐藏。预览导出遵循当前筛选。表格和 CSV 可把组件、标签转成可读文字，JSON 保留数组。

`createPreviewTable` 管理列宽、行高、滚动事件和当前渲染窗口。筛选后按新行数限制窗口起点，清表时取消待执行的滚动重绘，保留适应窗口的设置。见 `renderCurrentView`、`filteredPreviewRows`、`exportPreview` 和 `WebHtmlRenderTest`。

运行 `python test_fofatoto.py --browser`，在 180 秒内打开终端给出的本机地址。页面加载真实内嵌脚本，接口由模拟数据替代，不读取配置。等待标题和页面报告显示 `PASS`。保留第一页，在第二个标签页打开同一地址并附加 `#other`。两页应分别保留 First 和 Second。检查覆盖迟到的资料、待复核结果、缓存读写与淘汰、排序筛选、导出和长表滚动。

## 结果与文件

### DEC-017 数量上限与实际获取比例

`FofaClient.search_all_efficient` 先探测匹配总量。总量为 0 时直接完成，只有 1 条时目标为 1。设置正数上限时，目标取预估总量与上限中的较小值。CLI 的 `-l max` 和 Web 的上限 `0` 都以预估总量为目标。批量任务按每个目标分别计算。

任务进度按获取条数与任务目标计算，完成状态由后台任务发布。实际获取比例按已获取条数除以预估匹配总量计算，只用于展示。举例来说，总匹配 1000 条，上限 800 条，已获取 500 条时，进度为 62.5%，实际获取比例为 50%。预估总量为 0 时 Web 显示「—」。批量面板按目标数量报告整体进度，不混用多个目标的匹配总量。

上限约束获取结果条数。探测、重复数据和尾批可能额外占用额度，费用阻断仍按 DEC-030 执行。

数据变化、重复主机和停止条件都会影响实际数量，不能仅凭未达到估算值就断言中途出错。举例来说，无法解析时间字段时停止以避免重复请求，现有测试允许此时 `partial=False`。检测到游标没有严格推进时则标记部分完成，保留已有记录。两种情况有意分开测试。

回归见 `ExportLimitTest`、`SearchAllEfficientSmallTargetTest`、`test_bad_lastupdatetime_does_not_rerequest_same_window`、`test_non_advancing_cursor_stops_with_partial_results` 和提交 `2522f2b`。

### DEC-016 两次去重的对象不同

深度处理按主机识别重复记录，写文件时 `Exporter` 调用 `dedup_results` 按选定字段组合去重。CLI 指定 `--dedup` 时改用指定的字段组合，保留首次出现的记录。动态字段从 `_extra` 读取，避免不同值因缺少同名属性而合并。浏览器预览导出独立处理当前视图。

例如，两个已完成的批量子任务各返回一行，所选字段值完全相同。任务累计获取 2 条，导出后可以只剩 1 条。TXT 还会跳过没有可用输出值的行。排查数量差异时先核对统计发生在哪一步。

`_api_fields` 为本地生成的 `url` 补齐依赖，`_merge_dedup_fields` 为去重补齐字段。调整字段时检查 `_validate_web_field_categories`、`FieldConstantsTest`、`DedupTest` 和 `MergeDedupFieldsTest`。

### DEC-004 CSV 和 JSON 逐行写出

`Exporter._iter_dict_data` 逐行生成字典，避免在原始结果集合之外再复制一份完整字典列表。JSON 逐条生成缩进内容，CSV 按首次出现的顺序收集动态列。服务端下载通过 `_send_file` 分块写回。

这项优化针对序列化和下载阶段。结果列表、去重集合仍会占用内存。评估内存变化时分别测量结果持有、去重和写文件三个阶段。见 `ExporterTest`、v1.10.0 发布记录和提交 `8e306b2`。显式指定字段时的动态列边界见 DEC-025。

## 后台任务

### DEC-018 取消请求与最终结果分开处理

Web 导出和批量共用进程内的 `_ExportTaskManager` 实例。`_submit_web_export` 把任务和已绑定的执行参数交给 `submit`。管理器通过 `register` 在同一把锁下检查并登记任务，避免多标签页同时通过检查。已请求取消的任务不再占用并发名额，旧线程仍可能在等待网络请求返回或收尾。管理器在任务锁外创建和启动工作线程。任一步失败时，`submit` 把任务置为失败，释放名额。账号缓存通过 `busy()` 判断是否适合后台刷新。

运行中由 `EVENT_*` 事件通知控制台和 Web 回调。`_sleep_interruptible` 可以打断等待，已经发出的网络请求可能稍后才返回。`_complete_web_export` 在写文件前检查取消、放弃和失败状态。写文件期间也可能收到取消，因此 `_ExportTaskManager.finish` 在锁内再次核对取消标志，和结果字段、完成时间一起发布终态。已发布的终态不会被迟到的进度、取消或重复完成覆盖。放弃标志一旦设置就不能被后续保存请求撤销。

| 情况 | Web 任务结果 | 文件 |
| --- | --- | --- |
| 正常完成，包括成功但零条 | `done` | 生成快照，数据可为空 |
| 批量中每个目标都发生 API 错误 | `error` | 不生成 |
| 一部分目标发生 API 错误，另一部分成功但零条 | `done`，`partial=True` | 仍生成快照 |
| 子任务已返回部分结果 | 最终批量结果保留 `partial=True` | 保留可用结果 |
| 保存并取消，已有记录且写入成功 | `done`，`partial=True` | 可下载 |
| 放弃本次导出，或取消时没有记录 | `error` | 释放本次快照 |
| 快照写入失败 | `error` | 关闭本次未写完的快照 |

以上规则适用于 Web。CLI 无结果时不写文件，批量退出码见 DEC-024。相关历史为 `3933a78` 和 `2522f2b`。回归见 `ExportTaskTest`、`BatchPerTargetLimitTest`、`ExportCancellationTest` 和 `SleepInterruptibleTest`。

### DEC-028 进度快照与轮询绑定同一任务

管理器在任务锁内调用 `ExportTask.apply_progress` 和 `apply_batch_progress`。单次导出先更新计数再检查取消，批量子任务先检查取消再累计。保留部分结果时允许中断与完成事件收尾。

`_handle_progress` 调用管理器的 `snapshot`。管理器在锁内通过 `ExportTask.progress_snapshot` 一次读取状态、行数、耗时等公开字段，释放锁后才由处理器发送响应。运行中按当前时间计算耗时，结束后用 `finished_at` 固定耗时。快照与下载计数留在服务端。

浏览器原先每 800 毫秒发起一次请求，慢响应可能晚于完成响应到达，覆盖下载入口。深度导出和批量现在共用 `submitExport`。提交开始即登记 `activeExport`，`pollProgress` 处理完上次响应，再等待 800 毫秒请求下一次进度。只有当前任务可以更新面板、处理取消失败或解除忙碌状态。

取消期间继续等待终态，运行中响应不会撤掉「取消中」提示。收到 `done` 后保留 `downloadTaskId` 供下载，收到 `error` 后显示失败，两者都结束轮询。回归见 `test_progress_snapshot_stops_elapsed_time_and_excludes_private_fields` 和 `test_export_and_batch_share_serial_progress_polling`。

### DEC-019 下载窗口从任务完成时算起

长任务可能运行超过 30 分钟。若从创建时间起算，用户可能刚收到完成通知就无法下载。

`_ExportTaskManager.cleanup` 只处理已结束的任务，优先使用 `finished_at`，缺少完成时间才回退到 `created_at`。服务运行时每 60 秒检查一次，保留期为 30 分钟。清理线程由管理器启停，每次启动使用独立的停止信号。任务在锁内移出，快照在锁外关闭。`download` 在任务锁内登记和释放下载引用，转换与发送都在锁外执行。到期清理后不再接受新下载，已有下载由最后一个使用者关闭快照。

回归见 `test_cleanup_anchors_to_finished_at`、`test_cleanup_removes_expired_and_files`、`test_expiry_during_download_closes_only_after_last_reader` 和 `test_cleanup_timer_can_stop_and_restart_without_reusing_stop_signal`。

### DEC-026 新任务独占临时文件，Web 启动时清理旧版过期文件

旧版所有实例都在系统临时目录下使用 `fofa_web_exports`，共享临时目录的不同 Linux 用户可能因目录归属不同而无法导出。新任务直接使用 `tempfile.TemporaryFile`，独占创建、关闭即删除。POSIX 下文件没有可供其他进程按名称打开的目录项。下载名称只用于 HTTP 响应。服务重启后不恢复下载入口。

`_cleanup_legacy_web_exports` 在 Web 绑定成功后、处理请求前检查旧目录。旧版没有实例标记，因此只处理最后修改距今超过 30 分钟保留期及一次 60 秒清理间隔、符合旧导出命名规则的普通单链接文件。跳过符号链接、重解析点、无关文件和子目录。POSIX 要求旧目录归当前有效用户所有且无组及其他用户权限，按目录描述符检查并删除当前用户的文件。Windows 仅处理用户默认的 `%LOCALAPPDATA%\Temp`。不能确认或正在占用的文件保留，后续启动再检查。用户另存的文件和 CLI 输出不属于该清理范围。

回归见 `LegacyWebExportCleanupTest`。测试必须把临时目录和 Windows 用户本地目录指向隔离目录。跨进程验证时同时保留另一实例的下载，检查两个用户的文件独立性。

### DEC-036 后台任务只保留一份压缩快照，下载时按需转换

`_prepare_web_export` 在完成时通过 `Exporter` 去重，记录 CSV 列序和用户字段。`_WebExport` 把输出所需的字典和 TXT 值逐行写入 gzip 压缩快照。显式 JSON 选择的列可能无法还原 CSV 动态列和 TXT 值（DEC-025），因此保留两者需要的信息。任务管理器不长期持有结果列表。

下载 CSV、JSON 或 TXT 时，`render` 在当前快照的独立锁下读取并转换。CLI 与 Web 共用 `_write_csv_rows`、`_write_json_rows`、`_write_txt_values`。每次下载使用独立的 `SpooledTemporaryFile`，超过 1 MiB 时转到系统临时文件，发送或断开后关闭。先生成所选格式再发送长度及响应头，转换失败可以在保留期内重试。重复下载会重新转换，无需重新查询。回归见 `WebExportPrivacyTest` 和 `ExporterTest`。

## 成品与兼容性

### DEC-021 Nuitka 成品把首参数 -c 交给程序

成品曾在进入应用代码前拦截首参数 `-c`，导致带配置路径的账号检查异常退出。文件开头的 Nuitka 项目指令让应用自行解析它。当前程序不会通过 `sys.executable` 启动 Python 子进程。若引入多进程或自启动逻辑，需要重新评估这一前提。

`_app_config_dir` 在单文件成品中优先使用 `NUITKA_ONEFILE_DIRECTORY`。`NUITKA_ONEFILE_PARENT` 表示进程 ID，用作路径会把文件写到错误目录。显式 `--config` 只选择账号配置文件，更新检查仍使用默认应用目录的独立缓存。更新失败不阻止正常运行。

见提交 `c6f83c0`、`ConfigFileOptionTest` 和 `UpdateCheckTest`。在 [构建流程](../.github/workflows/build.yml) 中，`FOFATOTO_TEST_BINARY` 指定成品供 `CliSmokeTest` 检查。空配置下两种检查参数都应进入应用并返回 1。

### DEC-022 重定向输出保留可用编码

在西文环境中，向管道或文件打印中文可能导致程序提前退出。`_configure_output_stream` 分别检查标准输出和标准错误。重定向时启用行缓冲，原编码可以表示中文时保留它，例如 GBK。无法编码测试文本时切换到 UTF-8。交互终端另行处理。

见 v1.12.3 发布记录、`OutputStreamTest` 和 `test_redirected_output_with_western_code_page`。源码测试和编译成品测试各有价值，后者还能发现运行时入口差异。

## 待确认的行为

以下记录区分已观察到的实现与尚未确定的预期。修改前先核实原始需求、脱敏的实际样例和兼容性影响。这里的例子来自离线模拟，不能用来推断平台承诺或实际计费方式。

### DEC-023 Hunter 非空短页能否作为完整预览复用

`test_hunter_multipage_pagination_and_partial_recovery` 覆盖了最后一页较短且已达到总量的情况，也覆盖了未达到总量时后续页为空的情况。

另一个场景是报告总量 300、请求 200、先后返回 100 和 5 条。`HunterClient.search` 在非空短页结束，未标记 `partial`。在满足其他缓存条件时，浏览器会复用 105 条。需要确认这种短页是否已经代表平台允许返回的完整结果，再决定提示与缓存策略。

### DEC-024 CLI 批量退出码表示什么

`run_batch_search` 逐项打印错误并继续，向 `handle_batch_mode` 返回结果列表。全部子项出现 API 错误与全部成功但零条都可返回退出码 0。Web 对这两种结果有明确区分，`--check` 也有独立的退出码约定。

需要确认依赖 CLI 的脚本怎样判断“执行完毕”“全部失败”和“部分完成”。调整前应分别覆盖全失败、全空、成功与失败混合、子项部分完成四种情况，检查退出码、日志和文件。

### DEC-025 仅用于去重的动态字段是否应出现在 CSV

显式选择 `host`，额外按动态字段 `fid` 去重时，当前 CSV 会追加 `fid`，JSON 仅保留 `host`。提交 `344f99d` 涉及额外字段和 CSV 表头顺序，`8e306b2` 保留了按首次出现顺序追加动态列的逻辑。[README 的去重说明](../README.md#结果去重) 则说导出列由 `-f` 决定。

需要确认动态辅助字段是否属于例外，尤其要考虑已有 CSV 使用者。已确认的去重取值和列顺序规则见 `DedupTest` 与 `MergeDedupFieldsTest`，这些测试没有单独约定该场景的最终表头。

## 如何验证和更新

### 回归检查

先运行与决策对应的测试，再按 [仓库检查命令](../AGENTS.md#commands) 执行语法检查和完整离线测试。使用临时配置和模拟响应，避免依赖真实账号。涉及页面时另做脚本语法检查和浏览器行为检查。

以下场景需在浏览器中使用模拟响应重放。

| 场景 | 观察点 |
| --- | --- |
| 模拟 Hunter 响应后首次配置复核失败，再次提交相同预览，排序、排除、恢复并命中缓存 | 只发生一次平台查询，实时积分提示在排序和筛选后仍可见，命中缓存后隐藏 |
| 聚合结果仅看双源，再排除全部可见行，恢复后导出并切换来源 | 空视图可恢复，导出与可见行一致，切换来源后清空排序和筛选 |
| 分别用 `{}` 和 `{"size": 0, "results": []}` 模拟 FOFA 响应，每组重复查询两次 | 前者两次都报错，后者第二次命中缓存。旧版零结果须重新核实一次 |
| 延迟首个进度响应超过两个轮询间隔，再依次返回运行中和完成 | 同时最多一个进度请求。完成后轮询停止，三个下载按钮都使用完成任务的编号 |
| 保存并取消，先返回运行中再返回部分完成，下一任务开始后才返回旧取消请求的错误 | 运行中响应保留「取消中」提示，部分完成可以下载。旧错误不影响新任务的面板和轮询 |

### 记录规则

- **已确认** 的记录说明适用条件、设计原因和可验证的行为。测试只证明断言覆盖的情形，不能把相邻的未知情况一起认定为设计。
- **待确认** 的记录分别写出现状、依据和需要确认的问题。遇到文档与代码不一致时，先追溯相关变更，再决定更新哪一方。
- 已决定改变但尚未实施时标为 **计划调整**，区分现行行为和目标。新方案落地后将被替代的决策标为 **已废弃**，指向接替它的编号。
- 新增决策时分配下一个未使用的 `DEC-` 编号，同步更新索引。使用函数、类、测试名或历史提交定位依据，避免依赖易变的行号。
- 修改架构、兼容性约束或用户可见语义时，更新相关记录、回归用例和变更日志。纯排版、一般文案调整或仅更新版本号无需改写设计记录。
