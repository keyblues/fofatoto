# fofatoto

[![Stars](https://img.shields.io/github/stars/keyblues/fofatoto?style=flat&logo=github&label=Stars)](https://github.com/keyblues/fofatoto)
[![Release](https://img.shields.io/github/v/release/keyblues/fofatoto?label=Release)](https://github.com/keyblues/fofatoto/releases/latest)
[![Total Downloads](https://img.shields.io/github/downloads/keyblues/fofatoto/total?label=Downloads)](https://github.com/keyblues/fofatoto/releases)
[![License](https://img.shields.io/github/license/keyblues/fofatoto?label=License)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](#从源码运行)
[![Dependencies 0](https://img.shields.io/badge/Dependencies-0-2ea44f)](pyproject.toml)
[![Windows / Linux / macOS](https://img.shields.io/badge/Platforms-Windows%20%7C%20Linux%20%7C%20macOS-64748b)](https://github.com/keyblues/fofatoto/releases/latest)

> 轻量级 FOFA 网络空间资产查询工具：命令行 + 本地 Web UI，支持深度导出、批量查询、字段定制、智能去重与多格式输出，零第三方依赖。

[快速开始](#快速开始) · [功能展示](#功能展示) · [Web UI](#web-ui-模式) · [CLI 用法](#cli-基本用法) · [命令行参数](#命令行参数)

![FOFATOTO v1.10.0 即时预览：查询输入、字段 chip、账户状态、资产表格与多格式导出](https://github.com/user-attachments/assets/caab6885-c7da-48e1-b6e3-fe3cd5a92cfa)

*Web UI 即时预览界面，使用演示账号和示例数据。*

## 特性

- **零依赖** — 仅使用 Python 标准库，Python ≥ 3.11，无需安装任何第三方包
- **双入口** — 命令行（CLI）+ 本地 Web UI（即时预览 / 深度导出 / 批量模式），Windows 双击二进制即可打开 Web UI
- **浏览器查询缓存** — 即时预览重复查询直接复用 IndexedDB 中的结果，支持强制重新查询、手动清空、24 小时过期与容量自动淘汰；深度与批量导出不写浏览器缓存
- **深度导出** — 突破 FOFA 单次 10000 条限制，`before` 时间游标分批拉取，**账户额度内不消耗 F 点**；遇到限流/超时自动放慢节奏
- **批量查询** — 从文件读取多个目标，支持占位符替换，逐条执行并合并导出
- **Icon 同款查询** — 输入网站自动抓取 favicon 计算 `icon_hash`，一键查询使用相同图标的同框架/同产品网站，CLI 与 Web UI 均支持
- **字段定制** — CLI `-f` 指定返回字段；Web UI 字段 chip 支持搜索、增删与拖拽排序
- **智能去重** — 单字段、多字段组合及 `url` 去重，去重字段自动追加到查询请求
- **多格式导出** — CSV（UTF-8-BOM）/ JSON / TXT 三种格式
- **多账号与热更新** — 在 `config.toml` 配置账号，Web UI 可分别选择 FOFA 和 Hunter 账号，保存后可立即重新读取
- **访问鉴权** — 开启配置中的 `web_auth` 后，Web UI 需输入访问密钥登录（内嵌登录页，HMAC 签名 Cookie，30 天有效），改密钥即全员下线
- **更新检查** — 启动时对照 GitHub Releases，有新版本时在命令行和 Web UI 顶栏提示；检查失败不影响使用
- **中转站适配** — 自动识别第三方中转站（内置 `fafaapi.info`），账户信息统一展示
- **跨平台** — 提供 Windows / Linux / macOS 编译二进制，开箱即用

## 功能展示

以下截图使用 v1.10.0 的演示账号和示例数据。点击各项可展开查看。v1.11.0 新增的顶栏账号菜单见下文的[多账号配置说明](#配置和切换多个账号)。

<details>
<summary><strong>字段选择：分类查找、增删字段与拖拽排序</strong></summary>

点击字段行的「+」打开选取器，按核心、服务、位置、网络等分组选择字段，也可搜索字段名。已选字段显示为 chip，可删除或拖拽调整顺序；拖入查询框还能插入对应的查询条件。详见[字段定制](#字段定制)。

![字段选取器按核心、服务、位置、网络和证书分组展示字段，已选项高亮](https://github.com/user-attachments/assets/1f429a22-2091-42c2-835d-9055addba80e)

</details>

<details open>
<summary><strong>查询缓存：重复预览直接命中，支持强制重新查询</strong></summary>

相同查询、字段、数量、数据范围和账号可复用浏览器中的结果。命中后显示命中率与「重新查询」入口；设置面板中可查看缓存条数、占用和累计命中统计，也可关闭或清空缓存。缓存命中不会发送 FOFA 搜索请求，主动重新查询会使用查询额度。

![查询缓存命中提示、重新查询按钮，以及设置中的缓存开关、占用、命中率和清空入口](https://github.com/user-attachments/assets/85c05558-9d7d-43b1-9cb2-d6806c82b410)

</details>

<details>
<summary><strong>点选结果：「不看」本地排除，或追加为查询条件</strong></summary>

点击「不看」再点选单元格，可从当前表格排除该值，并通过红色 chip 随时恢复；点击「选取查询」再点选单元格，则把 `字段="值"` 追加到查询框。图中将 `server` 加入查询，并在本地排除了 `protocol="http"`，FOFA 总计仍保留原值。

![点选 server 生成查询条件，同时用不看 chip 排除 HTTP 结果，表格显示过滤后的统计](https://github.com/user-attachments/assets/53ec3aa4-8207-4da9-8641-32f42671f7cf)

</details>

<details>
<summary><strong>深度导出：时间游标分批拉取，实时查看进度与配额</strong></summary>

切换到「深度导出」，设置覆盖率、导出上限及数据范围后启动任务，**账户额度内不消耗 F 点**。面板展示进度、目标、配额和耗时，完成后下载 CSV / JSON / TXT；取消时可保留已获取的数据。详见[深度导出](#深度导出)。

![深度导出进行中：62.5% 进度、已获取数量、目标、总匹配、配额、耗时与取消入口](https://github.com/user-attachments/assets/ac39fbd7-b175-4b50-b3b3-061258b30d86)

</details>

<details>
<summary><strong>批量查询：占位符替换多个目标，合并为一份导出</strong></summary>

用 `domain="{}"` 作为基础查询，每行填写一个目标，程序自动替换占位符并逐个查询。可限制每个目标的导出条数，空行和 `#` 注释会跳过；完成后从同一面板下载合并结果。详见[批量查询](#批量查询)。

![三个示例域名的批量任务已完成，展示每目标上限、累计结果及 CSV、JSON、TXT 下载按钮](https://github.com/user-attachments/assets/55c40044-d9e6-4ab3-836f-a8417cd8b568)

</details>

<details>
<summary><strong>Icon 同款查询：从网站图标生成 icon_hash 条件</strong></summary>

点击「Icon 提取」并输入网站地址，提取成功后将 `icon_hash` 条件填入查询框，再搜索使用相同图标的网站；也可继续追加端口、域名等条件。CLI 同样支持网址、本地图标文件和已知 hash，详见[Icon 同款查询](#icon-同款查询)。

![Icon Hash 提取弹窗：输入网站地址后点击提取并填入，将图标 hash 用于查询](https://github.com/user-attachments/assets/0578da5c-a0f6-4925-aba2-4c20a80c757b)

</details>

## 快速开始

### 1. 下载

从 [Releases](https://github.com/keyblues/fofatoto/releases) 下载对应平台的二进制文件：

| 平台 | 架构 | 文件名 |
|------|------|--------|
| Windows | amd64 | `fofatoto.exe` |
| Linux | amd64 | `fofatoto` |
| Linux | arm64 | `fofatoto_arm64` |
| macOS | arm64（M 系列） | `fofatoto_mac_arm64` |

从 v1.12.1 起，发布页会列出每个文件的 SHA-256。Windows 可用 `Get-FileHash .\fofatoto.exe -Algorithm SHA256`，Linux 可用 `sha256sum fofatoto`，macOS 可用 `shasum -a 256 fofatoto_mac_arm64` 核对下载文件。升级时保留原来的配置文件，替换对应平台的程序即可。

**Windows 用户**可双击 `fofatoto.exe` 启动本地 Web UI。首次运行且没有已有配置时，程序会在可执行文件旁创建 `config.toml`，页面会提示配置文件路径。

**Linux 和 macOS 用户**按下载的文件名赋予执行权限并查看帮助。下文命令以 Linux amd64 为例，其他平台请替换为对应文件名。

```bash
# Linux amd64
chmod +x fofatoto && ./fofatoto --help

# Linux arm64
chmod +x fofatoto_arm64 && ./fofatoto_arm64 --help

# macOS arm64
chmod +x fofatoto_mac_arm64 && ./fofatoto_mac_arm64 --help
```

### 2. 配置

全新安装会生成以下 `config.toml`。**把 `key` 换成自己的 FOFA API Key 即可查询。**

```toml
# 可选。填写某个账号的 name，省略时使用第一个可用账号。
# default_account = "个人账号"

# 支持多账号切换，添加账号时复制整个 [[accounts]] 段。
[[accounts]]
# name = "个人账号"
# 使用中转服务时填写完整的 HTTP 或 HTTPS 地址。
url = "https://fofa.info"
key = "your-fofa-key-here"

# Web 登录默认关闭。开启时将 enabled 设为 true，并填写自己的访问密钥。
[web_auth]
enabled = false
secret = ""
```

`name` 是可选的本地名称。FOFA 顶栏和菜单优先显示它，省略时自动读取接口用户名。Hunter 菜单优先显示接口账号名称，接口名称不可用时显示配置的 `name`。没有可用名称时，FOFA 官方和 Hunter 账号显示服务名，FOFA 中转账号显示主机名。自动名称重复时，界面会加上序号以便区分。

`url` 需要包含 `https://` 或 `http://`，中转地址可以带路径前缀，例如 `https://relay.example/fofa`。程序内置 `fafaapi.info` 的专用账户接口适配，其余地址使用标准 FOFA 账户接口。旧版 JSON 也按同样的规则识别账户接口和显示名称。

#### 配置和切换多个账号

复制整个 `[[accounts]]` 段，填写新账号的 `url` 和 `key`。可以按需为任意账号填写 `name`，可以使用中文，去掉首尾空白后应保持唯一。暂时停用时，用 `#` 注释整个段，包括 `[[accounts]]` 这一行。恢复时取消整段注释。示例包含两个账号、一个注释掉的备用账号和可选的 Web 登录配置。 [完整 TOML 示例](config.example.toml)

- 可在第一个 `[[accounts]]` 前设置 `default_account = "工作号"`，值对应某个账号填写的 `name`。CLI 选用该账号，省略时选用第一个可用账号。Web 新标签页在该账号所属的服务中优先选择它，其他服务选择各自的第一个可用账号。显式指定无效名称时会显示配置提示。
- 从 Web 顶栏的账号按钮打开弹窗，可分别选择 FOFA 和 Hunter 账号。每个标签页会记住两个选择。两组并排显示所选账号的详情，窄窗口可在框内按服务切换，较矮窗口可点「查看详情」。同时选中两种账号时，顶栏显示 Hunter 的剩余权益积分和 FOFA 的剩余查询次数，FOFA 的剩余查询数量和过期时间可在弹窗查看；仅配置 Hunter 账号时，顶栏直接显示 Hunter 账号名称、服务状态和积分。即时预览按来源使用对应账号，聚合使用两边的选择。深度导出和批量查询使用 FOFA 账号，已提交的任务使用提交时的配置。
- 保存后可在账号弹窗或配置提示条点击「重新读取账号配置」。选中的账号被注释、删除或改名时，页面会提示重新选择。有本地名称的账号更换 Key 或服务地址时会保留选择，重新读取该账号的名称和额度，并清空使用旧凭据的预览。无本地名称的账号更换 Key 或服务地址后需要重新选择。
- Web 登录由可选的 `[web_auth]` 配置控制。将其中的 `enabled` 设为 `true` 并填写 `secret` 即可开启，详见下方「访问鉴权」。

#### 选择配置文件与旧版兼容

CLI 和 Web 默认优先读取脚本或可执行文件旁的 `config.toml`，其次读取旧版 `config.json`。两者都不存在时生成带注释的 TOML。旧版 JSON 可继续使用顶层的 `url`、`key` 和可选的 `web_auth`，读取和热更新会保留原文件内容及权限。 [旧版 JSON 示例](config.example.json)

如果试用过开发版，且 JSON 已含 `accounts` 数组，请在 `config.toml` 中为每个要启用的账号写一个 `[[accounts]]` 段，复制原有的 `url` 和 `key`。要保留别名，可填入 `name`。指定默认账号时，将 `default_account` 设为对应的 `name`。原来开启了 Web 登录的，请同时将 `enabled` 和 `secret` 复制到 `[web_auth]` 段。

`--config FILE` 可直接指定配置。相对路径按当前工作目录解析，`.toml` 按 TOML 读取，旧版 JSON 可使用 `.json`、其他后缀或无后缀。进程启动后只重新读取本次选中的文件。运行时新建另一份配置后，重启程序或显式指定路径即可使用。

```bash
./fofatoto -w --config ./accounts.toml
./fofatoto --check --config ./legacy.json
```

仓库会忽略示例中的私有 `accounts.toml`、默认配置及其 `.bak` 备份。使用其他自定义文件名时，可以将真实配置放在仓库目录之外。

CLI 和 Web 配置引导会显示实际读取的文件路径和格式。语法错误会标明行、列，运行中的 Web 服务会提示正在沿用上一次成功读取的配置。首次读取失败时，修复文件后刷新页面即可访问。账号字段错误会标明位置，例如 `accounts[1].url` 指第二个账号的地址。有其他有效账号时仍可使用。

## 使用指南

### Web UI 模式

无参数运行或双击二进制文件时，程序会启动本地 Web UI：

```bash
./fofatoto
```

也可以显式指定 Web 模式、端口和监听地址：

```bash
./fofatoto -w                  # 显式进入 Web 模式
./fofatoto -w --port 8090      # 指定端口（默认从 17380 自动探测，被占用则递增）
./fofatoto -w --host 0.0.0.0   # 监听所有网卡，供局域网访问
```

Web UI 默认监听 `127.0.0.1`（仅本机可访问），启动后自动打开系统浏览器。无图形环境（SSH 会话、Linux 无 DISPLAY）会自动跳过打开并提示手动访问地址；WSL 环境会调起 Windows 默认浏览器；显式指定 `--host` 后也不自动打开浏览器，按启动时打印的地址访问即可。

> 注意：Web UI 默认不开启访问鉴权。非回环监听时，局域网内任何人都能访问并使用你的查询额度，建议开启下方「访问鉴权」。

Web UI 提供三种模式：

| 模式 | 说明 |
|------|------|
| 即时预览 | 可选 FOFA、Hunter 单查或双源聚合，在表格中查看、筛选、排序和导出当前结果。FOFA 单查最多预览 10000 条。Hunter 单查与聚合默认均为 10 条（每源），两者均可选 10 至 1000 条（超过 100 条时 Hunter 自动分页）。排序和「不看」保留本次查询的各平台命中数 |
| 深度导出 | 后台按 `before` 时间游标分批拉取，页面展示进度、目标、配额、耗时，完成后下载 CSV / JSON / TXT |
| 批量模式 | 占位符批量替换目标，复用深度导出流程合并结果；可设每个目标的导出上限（0 为不限制）。空行和 `#` 开头的行会跳过 |

主要交互功能：

- 在即时预览的「来源」中选择 FOFA 或 Hunter，查询使用账号菜单里对应平台的已选账号。输入语法默认随来源，也可在「语法」中指定另一平台；Hunter 预览支持 10 至 1000 条（超过 100 条自动分页），使用平台的默认时间范围。[Hunter 个人查询说明](https://hunter.qianxin.com/home/helpCenter?r=5-1-2) · [Hunter 企业查询说明](https://hunter.qianxin.com/home/helpCenter?r=5-2-2)
- **字段选择和结果筛选**按平台提供返回字段。「不看」可在本地排除单元格的值；「选取查询」和拖入字段支持按当前平台与输入语法拼接查询条件。Hunter 的 `component` 与标签数组在表格和 CSV 中按可读文本显示，JSON 导出保留原始结构。
- **查询历史**按来源和输入语法提供内联建议，支持点击插入、删除与键盘上下选择。设置弹窗中的「显示历史记录」可以控制下拉框。
- **设置弹窗**：适应窗口宽度（开 = 表格贴合窗口无横向滚动，关 = 按内容自然列宽可横向滚动）、全部数据（搜索近一年之外的历史数据）、选取查询后自动搜索、显示历史记录，以及查询缓存开关、占用统计与清空按钮
- **账户信息**：点击顶栏账号名称可查看接口用户名、服务地址和额度。官方账号显示 VIP 状态，非官方地址显示「中转站」标签。头像缺失或加载失败时使用内置头像。配额缺失、为空或返回 `-1` 时显示 `—`，余额为 `0` 时保留 `0`。标准接口的额度沿用接口值，专用中转接口的总余额按返回条数、今日剩余按成功查询次数本地估算。账户信息每 3 分钟自动刷新，查询和导出任务结束后也会更新显示。
- **超长查询语句**：输入框聚焦时自动展开换行（浮起不挤动布局），失焦收起为单行，`Enter` 搜索、`Shift+Enter` 换行
- **Icon 提取**：即时预览设置旁的「Icon 提取」按钮，弹窗输入网站地址后自动提取 favicon 的 FOFA `icon_hash` 或 Hunter `web.icon`（MD5）并填入查询输入框，回车即查

即时预览默认启用浏览器查询缓存，刷新页面后仍可复用。缓存按平台、账号凭据、接口地址、实际执行的查询语句（经语法转换后的等价写法共享同一缓存，并规范化裸值引号与空白）、字段及顺序、数量和适用的「全部数据」选项区分。聚合缓存绑定两个已选账号，并在两边查询都成功时写入。命中时直接展示缓存结果并显示「缓存已命中，命中率 xx%」。点击「重新查询」会使用所选账号的额度并更新缓存。成功的空结果也会缓存。

如果查询已成功，但随后读取账号配置失败，请保留当前标签页。点击「重新读取账号配置」或再次提交相同查询，账号和凭据核对通过后就会显示已取回的结果，这次复核只读取本地配置。

设置中显示「缓存命中 x 次，命中率 xx%」。命中率按命中次数除以普通缓存查询次数计算，保留最多一位小数；主动「重新查询」、关闭缓存后的查询以及深度/批量导出不计入。统计保存在当前浏览器中，刷新页面继续累计；「清空查询缓存」只删除结果缓存，保留累计命中次数和命中率。

清空缓存后仅更新设置里的条数和占用，不显示成功提示。查询进行时在结果区下方的原位置显示蓝色「查询中...」提示框，结束后自动收起；错误在输入框附近以文字显示，底部不显示缓存清理等操作的成功消息。

缓存使用 IndexedDB，默认保留 **24 小时、最多 50 条、累计最多 50 MiB，单条最多 5 MiB**（按 UTF-8 结果数据和缓存键计量，不含浏览器内部存储开销）。页面打开时每分钟清理过期数据，页面重新打开时也会清理；写入前先清理过期条目，再淘汰最久未使用的条目。单条超限或浏览器存储不可用时，查询结果仍正常显示。设置中的「清空查询缓存」只清缓存，保留当前表格与查询历史；也可关闭缓存，后续查询直接请求所选平台。

**深度导出、批量导出的文件保存在服务端临时目录，不进入 IndexedDB，下载响应也禁用 HTTP 缓存。** 浏览器缓存按访问地址（协议、主机、端口）隔离；如需重启程序后继续复用，使用同一浏览器和固定地址，例如始终以 `--port 17380` 启动并访问 `http://127.0.0.1:17380`。

#### 即时预览的语法转换

在「来源」中选择要查询的平台，「语法」指定输入语句所属的平台。可以先粘贴语句再切换「语法」，输入框会保留原文。点击「搜索」会在请求前转换语句，也可以先点击「转换语法」，查看或编辑改写后的语句。转换本身在本机完成，无需平台账号。

| FOFA 输入 | 转为 Hunter |
|---|---|
| `domain=="example.com" && port=443` | `domain.suffix=="example.com" && ip.port="443"` |
| `host="example.com"` | `domain="example.com"` |
| `(title="演示" \|\| header="X-Example") && ip="192.0.2.0/24"` | `(web.title="演示" \|\| header="X-Example") && ip="192.0.2.0/24"` |

双向转换覆盖 IP 地址、IPv4 网段、端口、主域名、带点域名片段的包含匹配、标题、响应头、服务器、HTTP 状态码、协议、传输层协议、端口响应、ASN、AS 组织、国家代码、省市名称、ICP 备案号、证书文本与过期状态、证书持有者和颁发者、IPv6 标记，以及经「Icon 提取」配对的图标指纹。Hunter 的 `domain="example.com"` 会转换为 FOFA 的 `host="example.com"`，用于保留对子域名的包含匹配。Hunter 的旧字段名也可作为输入，例如 `port`、`domain_suffix`、`title`、`as_org` 和 `icp`。

转换保留括号、匹配与排除关系，以及英文双引号内的文字。混用 `&&` 和 `||` 时请用括号明确顺序。主机名的精确匹配或排除、渲染后正文、未配对的图标指纹、IPv6 网段、平台专属通配符等条件会在转换时提示具体原因和位置，可改用所属平台的原生查询。[FOFA 查询说明](https://fofa.info/) · [Hunter 查询说明](https://hunter.qianxin.com/home/helpCenter?r=8-1)

#### 聚合预览

在「来源」中选择「聚合」，选择输入所用的 FOFA 或 Hunter 语法，再填写查询。应用使用账号菜单里各自选中的账号，并发查询两个平台；「每源数量」支持 10 至 1000 条（超过 100 条时 Hunter 自动分页），分别应用于两个平台。查询会对另一平台使用等价转换，转换失败、账号不可用或接口报错的来源会单独显示原因。成功来源的结果仍可筛选、排序和导出。

结果表按标准化后的主机、IP、端口、协议和传输层合并本次返回的记录。不同站点、地址或协议以及身份不完整的记录各自显示。合并后「来源」列以徽章同时标明命中的平台，同一字段优先采用 FOFA 的值并用 Hunter 补齐空白。上方分别显示两边报告的命中数（悬停可看本次返回条数）以及双源重合数，表格的结果数按这次合并后实际展示的记录计算。

### 访问鉴权

需要 Web 登录时，可以按下面的写法编辑 `config.toml` 中的 `[web_auth]` 段。旧版 JSON 可继续使用顶层的 `web_auth` 对象。

```toml
[web_auth]
enabled = true
secret = "你的访问密钥"
```

请将示例密钥换成自己的随机密钥。程序拒绝纯空白、本页的示例密钥和 `config.example.toml` 中的示例密钥。首次启用时配置有误会阻止访问，在服务运行期间误填则沿用已生效的登录设置。

![开启 web_auth 后的中文登录页：输入配置中的访问密钥登录 Web UI](https://github.com/user-attachments/assets/13802d76-2cda-4bd0-9046-9d791c4f6391)

开启后的行为：

- 浏览器打开 Web UI 先看到内嵌的中文登录页，输入 `secret` 中的访问密钥登录；登录成功签发 HMAC-SHA256 签名的 `HttpOnly` Cookie，有效期 30 天，无需服务端会话存储。
- 鉴权开启后，首页会向未登录的浏览器显示登录页。查询、账号信息、导出下载等 API 都要求有效 Cookie，未登录时返回 401。
- 登录失败有全局限流保护（防在线爆破）：60 秒窗口内累计 5 次失败后进入 60 秒冷却，冷却期间登录请求快速返回 429、不再逐请求延时——并行连接既无法绕过限流，也不会占住服务线程。登录成功后失败计数立即清零。访问日志会记录每次登录的成功与失败（含 429）。
- Web UI 仅支持 HTTP（明文传输）：在不可信网络（公网映射、共享 Wi-Fi 等）下，鉴权 Cookie 存在被同网段嗅探后重放的可能。请仅在可信环境使用，并建议设置较长的随机访问密钥；若怀疑登录态泄露，修改 `web_auth.secret` 即可立即吊销全部已登录会话。
- 普通 Web 请求使用开始时读取的配置。手动重读先验证当前登录，读盘后再用新配置验证权限。修改 `web_auth.secret` 后，后续请求需要重新登录。已启用 Web 登录时，省略或误填鉴权字段会沿用当前登录设置。需要关闭登录时，显式将 `web_auth.enabled` 设为 `false`。
- 首次启用登录时缺少密钥，或显式设置 `secret = ""` 时，所有登录都会被拒绝，登录页会提示补齐配置。已有有效密钥时，热更新中遗漏 `secret` 会提示字段缺失并保留当前登录。

### CLI 基本用法

```bash
./fofatoto "FOFA 查询语法" [选项]
```

> 查询语法见 [FOFA 官方搜索入门指南](https://github.com/FofaInfo/Awesome-FOFA/blob/main/Get%20Started%20with%20FOFA/FOF%E5%85%A5%E9%97%A8%E6%8C%87%E5%8D%97_ZH/%E8%BD%BB%E6%9D%BE%E6%8E%8C%E6%8F%A1%E6%90%9C%E7%B4%A2%E6%8A%80%E5%B7%A7%E5%92%8C%E7%89%B9%E8%89%B2%E5%8A%9F%E8%83%BD.md)。

```bash
# 查询百度域名资产（默认 100 条，输出 CSV）
./fofatoto "domain=baidu.com"

# 指定输出文件
./fofatoto "domain=baidu.com" -o results.csv

# 限制返回数量
./fofatoto "domain=baidu.com" -l 1000 -o results.csv

# 指定输出格式
./fofatoto "domain=baidu.com" -json -o results.json
./fofatoto "domain=baidu.com" -txt -o results.txt
./fofatoto "domain=baidu.com" -csv -json -o results
```

未指定导出格式时默认输出 CSV；未指定输出文件名时自动生成 `fofa_results_YYYYMMDD_HHMMSS.csv`（后缀跟随格式）。

### 深度导出

将 `-l` 设为大于 10000 的值或 `max` 即可启用深度导出，通过普通查询接口按 `before` 时间游标分批获取匹配结果。

**在账户查询／数据额度内，深度导出不消耗 F 点**；每次请求仍计入查询次数和获取数据量。额度用尽后，继续查询或导出可能使用 F 点，详见 [FOFA 官方说明](https://fofa.info/vip)。

```bash
# 最多导出 50000 条
./fofatoto "domain=baidu.com" -l 50000 -o partial.csv

# 以匹配总量的 80% 为目标，使用默认覆盖率
./fofatoto "domain=baidu.com" -l max -o all.csv

# 覆盖 90% 的数据
./fofatoto "domain=baidu.com" -l max --fill 0.9 -o cover90.csv
```

深度导出工作流程：

1. 先用 `size=1` 探测总匹配数
2. 按 `before` 时间递进，每批最多拉取 10000 条
3. 自动去重合并，实时显示进度与配额消耗；遇到 `[-501]`、超时等临时失败自动放慢请求节奏
4. 匹配数大于 0 时，覆盖率取整后的抓取目标至少为 1 条。默认 80% 下只有 1 条匹配也会导出，不会写成空文件

### 批量查询

使用 `-b` 指定目标文件，配合占位符 `{}` 执行批量查询：

```bash
# targets.txt 内容：
# baidu.com
# qq.com
# google.com

./fofatoto "host={}" -b targets.txt -o batch.csv
```

等价于依次执行 `host=baidu.com`、`host=qq.com`、`host=google.com`，结果合并后统一导出。

批量查询行为：

- 查询语句中包含占位符时，文件每行的值替换占位符后逐条执行
- 查询语句中**不包含**占位符时，文件每行作为独立的 FOFA 查询语句执行
- 自动跳过空行和 `#` 开头的注释行（先去掉每行首尾空白）。Web 批量输入框按同一规则过滤，服务端展开占位符前再滤一次
- Web 批量里，每个目标都返回 FOFA API 错误时，任务记为失败并跳过导出。部分目标失败或任一深度查询只返回部分结果时仍写出导出（查询成功但 0 条也算成功），面板标为部分完成。取消时选择保留已有结果会生成部分导出，选择放弃或没有结果时会清理本次导出文件
- 查询之间间隔 2 秒，避免触发 API 限流
- 未指定 `-o` 时，输出文件名前缀为 `fofa_batch`（如 `fofa_batch_YYYYMMDD_HHMMSS.csv`，后缀跟随格式），不是单次查询的 `fofa_results`
- 支持自定义占位符：

```bash
./fofatoto 'domain=$TARGET' -b targets.txt -p '$TARGET' -o results.csv
```

### Icon 同款查询

输入一个网站，自动抓取其 favicon 并计算 `icon_hash`，即可查询 FOFA 中使用相同图标的网站——相同图标基本等于同一产品/框架的默认页面（如 OA、中间件控制台），是快速发现「同款」资产的常用手法：

```bash
# 查询与 example.com 使用相同图标的网站
./fofatoto --icon https://example.com

# 叠加过滤条件（位置参数作为附加条件自动 AND）
./fofatoto --icon https://example.com "port=443" -l 500 -o twins.csv

# 直接给本地 icon 文件或已知 icon_hash 整数
./fofatoto --icon ./favicon.ico -l max -csv
./fofatoto --icon -1588080585
```

- 目标支持三种形态：网站地址（缺省 scheme 自动补全，先 `https://` 失败回退 `http://`）、本地 icon 文件、已知 `icon_hash` 整数
- 提取流程：解析页面 `<link rel=...icon...>`（优先 shortcut icon，支持 data: URI 内嵌图标），找不到回退 `/favicon.ico`；目标直接指向图片时按图片处理
- 只抓取 `http`/`https`。每次连接前（含每一次重定向）校验协议与主机，拒绝回环、私网、链路本地、保留、未指定、组播和其他非全球地址，包括 `169.254.169.254` 与 IPv6 等价地址（映射地址、6to4、Teredo、NAT64）。重定向到 `ftp`、`file` 或其他协议会失败
- HTTPS 始终校验证书和主机名。本机回环监听和 CLI 可以使用本机 HTTP(S) 代理与 TUN Fake-IP。代理会自行解析域名，请只使用可信代理。可在配置文件的 `[icon]` 段设置 `use_proxy = false` 关闭此功能，或用 `proxy` 指定代理地址。
- Web 监听非回环地址（如 `--host 0.0.0.0`）时，图标抓取只直连已校验的公网地址。开启登录或显式设置代理也不会改变此限制。
- 抓取失败时命令行和 `/api/icon` 只提示「图标抓取失败」。超时、拒绝连接、HTTP 状态、响应为空、HTML 解析失败、页面没有可用图标，以及初始地址不是 http/https，都是这一句，也不回显地址（含跳转后的地址）。HTML 超过 2MB、图标超过 5MB 同样只返回这一句。原因类别只写在服务端日志里（协议、主机、端口）。Web 端不接受本地文件
- `icon_hash` 按 Shodan/FOFA 通用约定计算（base64 编码后的 MurmurHash3 x86_32 有符号 32 位），与 FOFA 网页版 icon 提取结果一致
- 提取结果与生成的查询语句会打印出来，`-l` / `-f` / `--dedup` / 深度导出等参数照常可用
- Web UI 中点即时预览设置旁的「Icon 提取」按钮，弹窗输入网址即可自动填入查询输入框；`-i` 与 `-b`、`-w` 互斥

### 字段定制

默认查询字段为 `host,ip,port,protocol,domain,title,server,country,city`，通过 `-f` 指定：

```bash
# 只查询并导出 IP 和端口
./fofatoto "domain=baidu.com" -f "ip,port" -o ips.csv

# 包含 URL 时自动补充 host、ip、port、protocol
# 注：url 是工具自定义字段（本地拼接），请求时自动从 API 字段中剥离
./fofatoto "domain=baidu.com" -f "url,title" -o urls.csv

# JSON 模式 - 仅输出请求的字段
./fofatoto "domain=baidu.com" -f "host,title" -json -o results.json
```

`-f` 支持 FOFA 全部可用字段。Web UI 字段选择器内置以下字段（按分类）：

| 分类 | 字段 |
|------|------|
| 核心 | `host` 域名/IP:端口 · `ip` · `port` · `protocol` · `domain` |
| 服务 | `title` 网页标题 · `server` Web 服务器 · `product` 产品名 · `version` 版本号 |
| 位置 | `country` 国家代码 · `city` 城市 · `region` 地区 · `country_name` 国家名称 · `latitude` 纬度 · `longitude` 经度 |
| 网络 | `asn` · `org` 机构名称 · `base_protocol` 基础协议 (tcp/udp) · `link` URL 链接 · `url` 工具自定义字段（按 host/port/protocol 本地拼接，请求时自动剥离） |
| 证书 | `cert` 证书信息 · `jarm` Jarm 指纹 · `icp` ICP 备案 · `cname` · `header` HTTP 响应头 · `banner` 协议 Banner |
| 时间 | `lastupdatetime` 最后更新时间 |
| 系统 | `os` 操作系统 · `product_category` 产品分类 |

### 结果去重

使用 `--dedup` 指定去重字段，去重字段会自动追加到查询请求中：

```bash
# 按 IP 去重
./fofatoto "domain=baidu.com" --dedup ip -o deduped.csv

# 按 IP + 端口组合去重
./fofatoto "domain=baidu.com" --dedup ip,port -o deduped.csv

# 按完整 URL 去重（自动调用 build_url 拼接）
./fofatoto "domain=baidu.com" --dedup url -o deduped.csv
```

### TXT 导出

TXT 模式根据查询字段自动决定输出内容：

| 查询字段 | 输出内容 |
|----------|----------|
| `-f ip` | IP 地址列表 |
| `-f domain` | 域名列表 |
| 其他 | URL 列表（`build_url` 用 `protocol` 填协议；`protocol` 为空时，443、8443、4443 视为 https，其余为 http；省略默认的 `:80` 和 `:443`，与 Web 链接同一规则） |

```bash
./fofatoto "domain=baidu.com" -f ip -txt -o ips.txt
./fofatoto "domain=baidu.com" -f domain -txt -o domains.txt
./fofatoto "domain=baidu.com" -txt -o urls.txt
```

### 搜索历史数据

默认仅搜索 FOFA 近一年内数据，使用 `--full` 可搜索全部历史：

```bash
./fofatoto "domain=baidu.com" -l max --full -o historical.csv
```

### 账户状态检测

`-c` 和 `--check` 都可查看账号状态，包括 VIP 等级、剩余额度和过期时间。自 v1.12.3 起，发布包支持直接使用 `-c --config ./accounts.toml`。使用旧版发布包时，请改用 `--check --config ./accounts.toml`，或将 `-c` 放在命令末尾。

将输出重定向到日志文件或管道时，如果原编码无法表示中文，程序会使用 UTF-8 写入。原本就能显示中文的编码（例如 GBK）会保留。

脚本可以读取 `--check` 的退出码。成功读取账号信息时返回 `0`，配置不可用、账号接口报错或没有可显示的字段时返回 `1`。退出码只反映能否读取账号信息，会员状态和剩余额度请看输出。普通查询启动时获取账号信息失败会提示错误，随后继续查询。

```bash
./fofatoto -c
./fofatoto --check --config ./accounts.toml
```

#### Hunter 账号额度

在 `config.toml` 中添加一个账号，填入 Hunter 个人中心的 API Key。个人、企业和企业子账号使用同样的配置，默认连接 `https://hunter.qianxin.com`。

```toml
[[accounts]]
name = "Hunter"
provider = "hunter"
key = "your-hunter-key-here"
```

在 Web 顶栏的账号弹窗中，选择 Hunter 账号可查看类型和积分。企业主账号和子账号以 `account` 显示名称，并展示订单起止时间。个人账号以 `username` 显示名称，并展示手机号、充值状态及适用的免费积分额度。

CLI 的 `-c` 可查看账号类型和积分。可在 TOML 顶层设置 `default_account = "Hunter"`，也可将上述账号配置单独保存为 `hunter.toml` 后运行 `./fofatoto --config ./hunter.toml -c`。

### 更新检查

启动时会检查 GitHub 最新 Release，有效缓存可直接复用。网络请求超时为 3 秒。发现新版本时，命令行在 Banner 下方打印下载地址，Web UI 顶栏的「新版本 vx.y.z」可打开对应发布页。

离线、超时或 GitHub 不可达时静默跳过，不中断查询或 Web 启动。成功结果缓存 12 小时，失败缓存 1 小时，避免每次启动都访问网络。

不需要检查时：

```bash
./fofatoto --no-update-check
```

或设置环境变量 `FOFATOTO_NO_UPDATE_CHECK=1`。

## 命令行参数

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `query` | 位置参数 | - | FOFA 查询语法字符串 |
| `--config` | 值 | 程序旁的 `config.toml`，其次是旧版 `config.json` | 指定 TOML 或旧版 JSON 文件路径，CLI 与 Web UI 均支持 |
| `-o, --output` | 值 | 自动生成 | 输出文件路径（含后缀） |
| `-l, --limit` | 值 | `100` | 最大返回数量，支持数字、`max` |
| `-f, --fields` | 值 | `host,ip,port,protocol,domain,title,server,country,city` | 控制 API 返回及导出字段 |
| `-csv` | 标志 | 否 | 导出 CSV 格式（UTF-8-BOM） |
| `-txt` | 标志 | 否 | 导出 TXT 格式 |
| `-json` | 标志 | 否 | 导出 JSON 格式 |
| `--dedup` | 值 | - | 按指定字段去重，逗号分隔 |
| `-i, --icon` | 值 | - | Icon 同款查询目标：网站地址 / 本地 icon 文件 / icon_hash 整数 |
| `-b, --batch` | 值 | - | 批量查询目标文件路径 |
| `-p, --placeholder` | 值 | `{}` | 批量查询占位符格式 |
| `--fill` | 值 | `0.8` | 深度抓取完成百分比（(0, 1]，仅 `-l`>10000 或 `max` 时生效） |
| `--full` | 标志 | 否 | 搜索全部历史数据 |
| `-v, --verbose` | 标志 | 否 | 显示详细查询信息 |
| `-w, --web` | 标志 | 否 | 启动 Web UI 模式（无参数时自动进入） |
| `--port` | 值 | 自动 | Web UI 端口号，默认从 17380 自动探测 |
| `--host` | 值 | `127.0.0.1` | Web UI 监听地址；`0.0.0.0` 监听所有网卡；指定后不再自动打开浏览器 |
| `-c, --check` | 标志 | 否 | 快速检测：仅显示账户信息后退出 |
| `--version` | 标志 | 否 | 打印版本并退出，不读写配置，不联网 |
| `--no-update-check` | 标志 | 否 | 跳过启动时的 GitHub 版本检查 |
| `-h, --help` | 标志 | - | 显示帮助信息 |

## 从源码运行

无需安装任何第三方依赖，Python ≥ 3.11 直接运行：

```bash
# 克隆仓库或只下载 fofatoto.py（单文件）
git clone https://github.com/keyblues/fofatoto.git
cd fofatoto

# CLI 查询
python fofatoto.py "domain=baidu.com" -l 10

# Web UI
python fofatoto.py -w
```

Windows 下若 `python` 不在 PATH，可用 `py -3` 代替：

```powershell
py -3 fofatoto.py "domain=baidu.com" -l 10
```

### 使用 uv

项目自带 `pyproject.toml` 与 `uv.lock`，可用 [uv](https://docs.astral.sh/uv/) 一键准备正确的 Python 版本并运行，无需手动安装 Python：

```bash
# 安装 uv 后直接运行（uv 按 requires-python 自动下载 ≥ 3.11 的解释器）
uv run fofatoto.py "domain=baidu.com" -l 10
uv run fofatoto.py -w

# 使用指定配置启动 Web UI
uv run fofatoto.py -w --config ./official.json

# 指定 Python 版本
uv run --python 3.12 fofatoto.py "ip=1.1.1.1" -l 5
```

`uv run` 会按 `pyproject.toml` 自动创建并同步项目环境；本项目零第三方依赖，环境里只有解释器本身。

## 架构

```
+-----------------+
|   用户输入       |  查询语句 (FOFA 语法)
+--------+--------+
         |
+--------v--------+        +----------+
|  参数解析器      |  --->  |  配置加载 |  (TOML / 旧版 JSON，按请求热更新)
+--------+--------+        +----------+
         |
+--------v------------------+
|  FofaClient               |  +--------+
|  · search()               |  | FOFA   |  API v1/search/all
|  · search_all_efficient() |  |  API   |  API v1/info/my
+--------+------------------+  +--------+
         |
+--------v--------+
|  数据处理层      |  · 去重 / 字段补全 / URL 拼接
+--------+--------+
         |
+--------v--------+
|  导出层         |  · CSV / JSON / TXT
+-----------------+
```

Web UI 由 `http.server` 提供，默认监听 `127.0.0.1`，可用 `--host` 变更。页面、样式和脚本均内嵌在程序中。账号头像可使用接口提供的图片地址，加载失败时显示内置头像。服务端以多线程处理查询、导出和进度请求。即时预览使用浏览器 IndexedDB 缓存。`GET /api/config` 仅读取本地配置，返回可选账号和当前账号的缓存标识。开启 `web_auth` 后，`/api/auth/login` 签发用于页面和 API 认证的 HMAC 签名 Cookie，`/api/auth/logout` 用于登出。

## 构建指南

从源码构建需要先安装 Nuitka 和系统依赖。

Debian、Ubuntu 等发行版把系统 Python 标成外部管理（PEP 668），直接 `pip install` 会被拒绝。安装 nuitka 和 zstandard 时使用虚拟环境，或加上 `--break-system-packages`：

```bash
python3 -m venv .venv
.venv/bin/pip install nuitka zstandard

# 或者装进当前系统 Python
pip install --break-system-packages nuitka zstandard

# Linux 还需要 C 编译器、Python 头文件和 patchelf
apt install gcc python3-dev patchelf
```

没有这项限制时（例如 Windows，或当前已经在虚拟环境里），仍用 `pip install nuitka zstandard`。

### 编译命令

调用的解释器必须是装有 Nuitka 的那个。使用上面的虚拟环境时，Linux / macOS 把 `python3` 换成 `.venv/bin/python`，Windows 把 `python` 换成 `.venv\Scripts\python`。

```bash
# Linux / macOS
python3 -m nuitka --onefile --lto=yes --static-libpython=yes --remove-output --assume-yes-for-downloads --python-flag=no_site,no_docstrings --noinclude-default-mode=nofollow --output-dir=dist --output-filename=fofatoto fofatoto.py

# Windows (PowerShell 需要单行命令)
python -m nuitka --onefile --lto=yes --remove-output --assume-yes-for-downloads --python-flag=no_site,no_docstrings --noinclude-default-mode=nofollow --output-dir=dist --output-filename=fofatoto.exe fofatoto.py
```

项目使用 GitHub Actions 自动构建多平台二进制（push `v*` 标签或手动触发），配置见 `.github/workflows/build.yml`。

## 许可证

[GNU GPL v3](LICENSE)
