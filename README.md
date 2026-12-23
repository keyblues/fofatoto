# fofatoto

[![Stars](https://img.shields.io/github/stars/keyblues/fofatoto?style=flat&logo=github&label=Stars)](https://github.com/keyblues/fofatoto)
[![Release](https://img.shields.io/github/v/release/keyblues/fofatoto?label=Release)](https://github.com/keyblues/fofatoto/releases/latest)
[![Total Downloads](https://img.shields.io/github/downloads/keyblues/fofatoto/total?label=Downloads)](https://github.com/keyblues/fofatoto/releases)
[![License](https://img.shields.io/github/license/keyblues/fofatoto?label=License)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](#从源码运行)
[![Dependencies 0](https://img.shields.io/badge/Dependencies-0-2ea44f)](pyproject.toml)
[![Windows / Linux / macOS](https://img.shields.io/badge/Platforms-Windows%20%7C%20Linux%20%7C%20macOS-64748b)](https://github.com/keyblues/fofatoto/releases/latest)

**fofatoto** 是一个单文件的网络资产查询工具，支持 FOFA 和 Hunter。可以在本地 Web 界面切换账号、对照两个平台的结果，也可以用命令行检查账号或导出 FOFA 数据。运行源码只需 Python 3.11 或更高版本，使用发布包无需安装 Python。

[下载最新版](https://github.com/keyblues/fofatoto/releases/latest) · [快速开始](#快速开始) · [账号配置](#账号配置) · [Web UI](#web-ui-模式) · [命令行](#cli-基本用法) · [参数表](#命令行参数) · [截图](#功能展示) · [常见问题](#常见问题) · [从源码运行](#从源码运行) · [更新日志](CHANGELOG.md)

![fofatoto v1.12.3 双源聚合预览，表格中以蓝色、绿色和紫色标注不同来源](docs/images/overview.png)

*图中为演示数据。FOFA 和 Hunter 各返回 10 条，其中 6 条重合，合并后共 14 条。*

## 特性

| 功能 | FOFA | Hunter |
| --- | --- | --- |
| Web 多账号切换、查看额度 | 支持 | 支持 |
| Web 即时预览 | 默认 100 条，最多 10,000 条 | 默认 10 条，最多 2,000 条 |
| Web 双源聚合 | 每源默认 10 条，最多 2,000 条 | 每源默认 10 条，最多 2,000 条 |
| Web 预览结果筛选、复制、导出 | 支持 | 支持 |
| 命令行检查账号（`-c` 或 `--check`） | 会员状态、额度等 | 账号类型、积分等 |
| 命令行查询、深度导出、批量模式 | 支持 | 暂不支持 |

只配置一个平台就能使用对应功能。两种语法可以在本机相互转换，转换本身不需要 API Key。请只处理已获授权的资产数据。

## 快速开始

### 1. 下载

选择与系统和处理器对应的文件。下表的下载链接始终指向最新正式版。

| 平台 | 下载 | 首次运行前 |
| --- | --- | --- |
| Windows x86-64 | [fofatoto.exe](https://github.com/keyblues/fofatoto/releases/latest/download/fofatoto.exe) | 放到有写入权限的文件夹，可直接双击 |
| Linux x86-64 | [fofatoto](https://github.com/keyblues/fofatoto/releases/latest/download/fofatoto) | `chmod +x fofatoto` |
| Linux ARM64 | [fofatoto_arm64](https://github.com/keyblues/fofatoto/releases/latest/download/fofatoto_arm64) | `chmod +x fofatoto_arm64` |
| macOS Apple Silicon | [fofatoto_mac_arm64](https://github.com/keyblues/fofatoto/releases/latest/download/fofatoto_mac_arm64) | `chmod +x fofatoto_mac_arm64` |

<details>
<summary>校验下载文件和升级旧版本</summary>

从 v1.12.1 起，[发布页](https://github.com/keyblues/fofatoto/releases/latest)会列出四个文件的 SHA-256。请对照下载版本和文件名核对。

```powershell
Get-FileHash .\fofatoto.exe -Algorithm SHA256
```

```bash
# Linux，ARM64 用户将文件名换成 fofatoto_arm64
sha256sum fofatoto

# macOS
shasum -a 256 fofatoto_mac_arm64
```

升级时，先下载仍需保留的 Web 导出文件，再退出旧程序。保留原有配置，只替换对应平台的可执行文件。已有 `config.json` 或 `config.toml` 都可以继续用。

</details>

### 2. 启动

在下载目录打开终端。`--version` 离线显示版本并退出，直接启动程序则打开 Web 界面。

**Windows PowerShell**

```powershell
.\fofatoto.exe --version
.\fofatoto.exe
```

**Linux 或 macOS**

```bash
# 以下以 Linux x86-64 为例，其他平台按上表替换文件名
./fofatoto --version
./fofatoto
```

默认只监听本机。程序从 `127.0.0.1:17380` 开始寻找可用端口，浏览器没有自动打开时，请访问终端打印的完整地址。运行期间保持终端打开，按 `Ctrl+C` 停止服务。

### 3. 配置

首次启动时，如果程序旁没有配置文件，会自动创建 `config.toml`。打开页面或终端提示的文件，按需要选择一种方式。

- **只用 FOFA** 时，把第一个账号的 `key` 换成自己的 API Key。
- **只用 Hunter** 时，注释或删除整个 FOFA 账号段，取消 Hunter 账号段的注释并填入 Key。页面会自动选中 Hunter。
- **同时使用两个平台** 时，保留两个账号段并分别填写各自的 Key。

保存后在 Web 页面点击「重新读取账号配置」，打开顶栏账号菜单核对账号和额度。也可以另开一个终端运行[账号检查](#账户状态检测)。

> 请将 API Key 和 Web 登录密钥分开设置。不要把真实配置文件、备份或包含凭据的截图提交到仓库。

## 账号配置

下面是一份双平台示例。每个账号以 `[[accounts]]` 开始，保留需要的账号段即可。`default_account` 是可选项，必须写在第一个账号段之前。

```toml
default_account = "工作号"

[[accounts]]
name = "工作号"
url = "https://fofa.info"
key = "your-fofa-key-here"

[[accounts]]
name = "Hunter"
provider = "hunter"
key = "your-hunter-key-here"

[web_auth]
enabled = false
secret = ""
```

[完整 TOML 示例](config.example.toml) · [旧版单账号 JSON 示例](config.example.json) · [配置 Web 登录](#访问鉴权)

### 配置和切换多个账号

| 设置 | 使用规则 |
| --- | --- |
| `name` | 可选的本地名称。填写后须在所有平台的账号中唯一。去掉首尾空白后同名的账号都会被跳过 |
| `provider` | 省略时使用 FOFA。Hunter 账号填写 `"hunter"`，默认连接 `https://hunter.qianxin.com` |
| `url` | FOFA 官方地址为 `https://fofa.info`。自定义服务地址需要包含协议，可带路径前缀。只向可信服务提供对应的 Key |
| `default_account` | CLI 使用这个名称对应的账号。省略时选第一个可用账号。只保留 Hunter 时，请同步修改或删除示例中的默认账号设置 |

Web 会在**每个标签页**分别记住一个 FOFA 和一个 Hunter 账号。新标签页优先选择默认账号，另一平台选用它的第一个可用账号。聚合预览使用两边的选择，已经提交的导出任务继续使用提交时的配置。

已命名账号更换 Key 或服务地址后，页面会保留选择并清除旧凭据对应的预览。删除、停用、改名，或更换未命名账号的凭据后，可能需要重新选择账号。

临时停用账号时，请连同 `[[accounts]]` 一起注释。账号段不支持 `enabled` 字段。`[web_auth]` 下的 `enabled` 只控制 Web 登录。

### 选择配置文件与旧版兼容

程序按以下顺序确定配置文件。

1. 指定 `--config FILE` 时只使用该路径。相对路径从当前工作目录计算，`.toml` 文件按 TOML 读取，其他后缀按旧版 JSON 读取。指定的文件不存在时，程序会尝试在该路径创建模板。
2. 未指定路径时先找脚本或可执行文件旁的 `config.toml`，没有时再找同目录的 `config.json`。
3. 两者都不存在时创建 `config.toml`。Linux 和 macOS 上新建文件的权限为 `0600`，已有文件的内容和权限保持不变。

```bash
./fofatoto -w --config ./accounts.toml
./fofatoto --check --config ./legacy.json
```

运行中的 Web 服务只会重新读取启动时选中的文件。新增另一份配置后，重启程序或显式指定路径。读取失败时，已有服务会提示并沿用上次成功读取的配置。首次读取失败时，请先修复文件，再刷新页面。

旧版单账号 JSON 可继续保留顶层的 `url`、`key` 和 `web_auth`。如果开发版 JSON 中包含 `accounts` 数组，请把各账号分别迁移到 TOML 的 `[[accounts]]` 段，同时保留需要的 `[web_auth]` 设置。

仓库的 [.gitignore](.gitignore) 已忽略 `config.toml`、`accounts.toml`、`config.json` 和这些文件的 `.bak` 备份。使用其他自定义名称时，建议把真实配置保存在仓库之外。

## 使用指南

### Web UI 模式

无参数运行和使用 `-w` 都会启动 Web 界面。如果需要固定端口或手动打开浏览器，可以选用下面的命令。

```bash
# 指定端口，启动时尝试打开浏览器
./fofatoto -w --port 8090

# 显式指定监听地址，不自动打开浏览器
./fofatoto -w --host 127.0.0.1 --port 8090
```

> **Web 登录默认关闭。** 内置服务使用 HTTP。保持默认的本机监听即可在自己的电脑上使用。若要在可信局域网共享，请先配置[访问鉴权](#访问鉴权)，并确认访问者有权查看账号信息、使用额度和下载结果。

#### 即时预览的语法转换

「来源」决定实际使用的平台，「语法」说明输入内容属于哪个平台。手动切换语法会保留输入框里的文字。单平台预览可选「随来源」，聚合预览需要明确选择 FOFA 或 Hunter 语法。

- 点击「转换语法」「转为 FOFA」或「转为 Hunter」可先在本地查看转换结果。转换过程不会向平台提交查询。
- 两个平台的字段和匹配规则并非完全对应。遇到不能等价转换的条件，页面会指出位置和原因。混用 `&&` 和 `||` 时，用括号明确顺序。
- 查询历史按来源和语法分别保存。`Enter` 提交，`Shift+Enter` 换行，可在设置里关闭历史建议。

#### 聚合预览

聚合预览会使用两个平台各自的账号和额度。「每源数量」分别作用于两个平台。例如选择 10 条时，两边各返回至多 10 条，合并后表格可能少于 20 行。

| 页面上的数字 | 含义 |
| --- | --- |
| FOFA 命中、Hunter 命中 | 各平台报告的总匹配数。悬停可查看这次实际返回的条数 |
| 双源 | 本次返回的数据中，能在两个平台之间合并的记录数 |
| 表格结果 | 合并后符合当前来源筛选和本地排除条件的记录 |
| 独立 IP | 根据可用 IP 信息统计。无法统计时显示 `—` |

程序根据主机、IP、端口、协议和传输层信息合并记录。身份信息不足的记录会分开显示。合并时同一字段优先保留 FOFA 的值，缺失项由 Hunter 补充。

点击「FOFA 命中」「Hunter 命中」或「双源」可筛选来源，再次点击取消。某一来源不可用时，页面会单独显示原因，另一来源已返回的结果仍可查看和导出。**部分结果不会写入预览缓存。**

#### 表格操作

| 想做什么 | 操作 |
| --- | --- |
| 调整字段 | 点字段行的「+」搜索和选择，拖动已选字段调整顺序 |
| 复制单元格 | 双击或右键点击非空单元格。按住 `Shift` 再右键可打开浏览器菜单 |
| 临时隐藏某个值 | 使用「不看」点选单元格，点击对应的排除标签即可恢复 |
| 保留当前视图 | 导出预览中的 CSV、JSON 或 TXT。来源筛选和「不看」会影响导出内容 |
| 保留嵌套数据 | Hunter 组件、标签等数组在表格和 CSV 中显示为文本，JSON 保留原始结构 |

#### 查询缓存

即时预览默认使用浏览器 IndexedDB。相同平台、凭据、接口地址、实际执行的语句、字段顺序、数量和适用的数据范围，可复用之前的完整结果。聚合缓存同时绑定两个账号。正常返回的零条结果也会缓存。

- FOFA 响应缺少总量或结果列表时会报错。任一来源报告有匹配却没有返回记录时，保留总量，跳过缓存。升级后首次再次查询旧版 FOFA 零结果时会重新请求，可能占用额度。
- 命中缓存后点击**「重新查询」**，会移除这一条缓存并向所选平台重新请求，可能消耗额度。
- 在**「设置」**中可以关闭缓存，也可以查看占用和命中率。清空缓存保留当前表格、查询历史与累计统计。主动刷新和关闭缓存后的请求不计入命中率。
- 缓存保留 **24 小时**，最多 50 条、合计 50 MiB，单条最多 5 MiB。超限或存储不可用时仍然显示结果。
- 缓存按浏览器、协议、主机和端口隔离。`localhost` 和 `127.0.0.1` 的缓存互不共享，换端口也一样。

#### 后台导出与下载

深度导出和批量模式使用 FOFA 账号。同一个 Web 服务一次只运行一个后台导出任务。取消时可以保留已经获取的结果或放弃本次导出。

每个任务在运行程序的电脑上临时保留一份压缩结果。点击下载时才生成所选的 CSV、JSON 或 TXT，重复下载无需再次查询。大文件转换时会额外占用系统临时空间，下载结束后释放。后台导出不写入浏览器预览缓存。

**请在任务结束后 30 分钟内下载，并在下载完成前保持服务运行。** 服务每分钟清理一次过期任务和文件，重启后无法通过原任务找回下载链接。下次启动 Web 服务时，程序会尝试清理旧版 `fofa_web_exports` 目录里已过期的导出文件。Windows 仅清理用户默认临时目录中的旧文件。

### 访问鉴权

编辑已有的 `[web_auth]` 段，避免重复声明。请先把示例中的 `secret` 换成独立的随机密钥，保存后再登录。

```toml
[web_auth]
enabled = true
secret = "你的访问密钥"
```

- 登录时输入 `secret` 中设置的访问密钥。程序会拒绝纯空白和文档中的示例密钥。开启登录后显式设置 `secret = ""` 会阻止所有登录，直到配置修复。
- 登录成功后，浏览器会收到有效期为 30 天的 `HttpOnly` 签名 Cookie。更换密钥后，已有登录会话失效。未登录的 API 请求返回 `401`。
- 60 秒内累计**登录失败 5 次**时，所有客户端进入 60 秒冷却期，期间登录请求返回 `429`。
- 如果在**热更新**时遗漏已启用的登录设置或误填字段，服务会提示并保留当前有效设置。要明确关闭登录，请将 `enabled` 设为 `false`。

登录不会加密 HTTP 传输。不要直接把内置服务暴露到公网。共享电脑上使用后，请留意浏览器中保留的预览结果和查询历史。

### CLI 基本用法

Linux 和 macOS 使用对应的可执行文件名。Windows PowerShell 将下文的 `./fofatoto` 替换为 `.\fofatoto.exe`。从源码运行时替换为 `python fofatoto.py`。

```bash
./fofatoto --help
./fofatoto --version
./fofatoto --check
```

命令行查询使用默认 FOFA 账号。普通查询的调用形式为 `./fofatoto "FOFA 查询语句" [选项]`。Hunter 账号可以在命令行检查额度，查询请使用 Web 即时预览。

### 账户状态检测

`--version` 不联网，也不会生成配置。`-c` 和 `--check` 会读取当前配置并调用默认账号的信息接口。`--no-update-check` 只关闭 GitHub 更新检查。

```powershell
# Windows PowerShell，使用已有的自定义配置
.\fofatoto.exe -c --config .\accounts.toml
$LASTEXITCODE
```

```bash
# Linux 或 macOS，使用已有的自定义配置
./fofatoto --check --config ./accounts.toml
echo $?
```

| 退出码 | 账号检查结果 |
| --- | --- |
| `0` | 成功读取可显示的账号信息。余额为零也可能成功，会员状态和剩余额度请看输出 |
| `1` | 没有可用账号、账号接口请求失败，或响应中没有可展示字段 |

从 v1.12.3 起，发布包支持把 `-c` 放在其他选项之前。旧版用户可改用 `--check` 或将 `-c` 放到命令末尾。标准输出和错误输出重定向到文件或管道时，无法表示中文的编码会切换到 UTF-8，GBK 等支持中文的编码会保留。

#### Hunter 账号额度

在[账号配置](#账号配置)中设置 `provider = "hunter"`。在 Web 顶栏选择 Hunter 账号可查看类型、权益积分和适用的免费额度。命令行需要将该账号设为默认账号，或使用只含该账号的配置文件。

#### 额度刷新与显示

Web 页面约每 3 分钟向本地服务请求一次当前可见的账号信息。服务端按凭据缓存账号状态，通常成功后缓存 10 分钟，失败后等待 1 分钟再试。Hunter 查询后可提前刷新。

FOFA 标准接口使用返回的额度，专用中转接口按本地记录估算余额。页面上的 `—` 表示没有可展示的数值，`0` 表示余额为零。

#### FOFA 权限与 F 点保护

会员可用的查询条件和返回字段分别受限。账号检查成功后，个别字段仍可能不可用。详见[会员等级与字段说明](docs/DESIGN.md#fofa-权限与费用)。

**目标是避免消耗 F 点。** 程序会在已知查询次数用尽或剩余数据量不足以覆盖本次请求时提前拦截。收到明确的额度或权限限制后停止当前任务，不再重试或继续下一个批量目标。平台报告涉及正数 F 点时，程序会保留可用结果，阻止同一进程内使用同一接口和密钥继续查询。请先核对账单和账号额度。

[FOFA 官方说明](https://fofa.info/vip)提到免费额度用完后仍可使用 F 点。保护依赖已取得的账号信息和平台反馈，未知额度时仍允许请求。已发出的请求可能扣费，其他进程也可能同时使用该账号。**如果必须保证零扣费，请勿以真实账号试查。**

### 导出文件

CLI 未指定格式时默认导出 CSV。`-o` 设置文件名，`-csv`、`-json` 和 `-txt` 决定输出格式。要保存 JSON，请同时指定 `-json -o results.json`。使用 `-csv -json -o results` 可生成 `results.csv` 和 `results.json`。

| 格式 | 输出内容 |
| --- | --- |
| CSV | 带 BOM 的 UTF-8 表格，方便用电子表格软件打开 |
| JSON | UTF-8 编码的记录数组，适合交给其他程序处理 |
| TXT | 每行一个值，具体内容取决于选择的字段 |

默认文件名使用 `fofa_results_YYYYMMDD_HHMMSS`，批量任务使用 `fofa_batch_YYYYMMDD_HHMMSS`。相对路径从当前工作目录计算。已有同名文件时，程序会追加 `_1`、`_2` 等序号，实际保存位置以终端输出为准。CLI 没有取得任何记录时不会生成文件。

#### 字段定制

`-f` 接受用逗号分隔的字段名。默认字段为 `host,ip,port,protocol,domain,title,server,country,city`。可用字段还取决于平台及账号权限。`url` 由程序在本地生成。

<details>
<summary>查看 FOFA 字段选择器中的分类</summary>

| 分类 | 字段 |
|------|------|
| 核心 | `host` 域名/IP:端口 · `ip` · `port` · `protocol` · `domain` |
| 服务 | `title` 网页标题 · `server` Web 服务器 · `product` 产品名 · `version` 版本号 |
| 位置 | `country` 国家代码 · `city` 城市 · `region` 地区 · `country_name` 国家名称 · `latitude` 纬度 · `longitude` 经度 |
| 网络 | `asn` · `org` 机构名称 · `base_protocol` 基础协议 (tcp/udp) · `link` URL 链接 · `url` 本地生成的链接 |
| 证书 | `cert` 证书信息 · `jarm` Jarm 指纹 · `icp` ICP 备案 · `cname` · `header` HTTP 响应头 · `banner` 协议 Banner |
| 时间 | `lastupdatetime` 最后更新时间 |
| 系统 | `os` 操作系统 · `product_category` 产品分类 |

</details>

#### 结果去重

CLI 默认按所选字段的组合去重。如果指定 `--dedup`，只有指定字段的组合参与去重，保留首次出现的记录。去重所需的额外字段会自动补入请求，导出列仍由 `-f` 决定。

#### TXT 导出

只选择 `ip` 时输出 IP 地址，只选择 `domain` 时输出域名。其他组合通常输出 URL。CLI 在缺少主机信息时会尝试使用 IP，没有可用值的记录会跳过。因此 TXT 行数可能少于 CSV 的数据行数。

#### 深度导出

FOFA 深度导出先估算匹配总量，再按时间分批读取。**只需设置数量上限。** 设置正整数时，导出目标取上限与预估总量中的较小值。CLI 的 `-l max` 和 Web 的上限 `0` 都表示不限制条数，以预估总量为目标。分批过程中会按主机去重，实际写入的条数还受后续去重和数据变化影响。

数量上限控制结果条数。探测、重复数据和尾批请求也可能占用账号额度，实际用量以服务商账单为准。任务显示「部分完成」时，请先查看提示再使用导出文件。

#### 批量查询

CLI 使用 UTF-8 文本文件，每行一项。基础语句中有占位符时逐行替换，没有时按行读取完整语句。CLI 与 Web 都会去除首尾空白，跳过空行和以 `#` 开头的注释行。

Web 的「每目标上限」对每一项单独生效，`0` 表示不额外限制。部分目标失败时仍可下载成功部分，全部失败时不生成文件。CLI 的 `-l` 接受正整数或 `max`，不接受 `0`。

#### 搜索历史数据

FOFA 的「全部数据」选项对应 CLI 的 `--full`，仅影响请求的数据时间范围，数量上限仍然有效。Hunter 与聚合预览可在「设置」中选择「Hunter 时间范围」（默认为**一个月**，不传时间参数沿用平台默认近一个月范围；可选**半年**或**一年**，按北京时间传递含首尾 180 / 365 天的 `YYYY-MM-DD` 起止日期）。按 [Hunter 积分规则](https://hunter.qianxin.com/home/helpCenter?r=7-1)，API 查询一律扣除权益积分，与所选时间范围无关。

#### Icon 同款查询

图标相同只能说明图标数据匹配，无法据此确认网站使用同一产品或归属同一组织。CLI 可读取本地图标文件，Web 不接受本地文件路径。

图标抓取只允许 HTTP 和 HTTPS，并校验 HTTPS 证书。HTML 和图标的大小上限分别为 2 MiB 和 5 MiB。仅在本机回环监听或 CLI 下可使用可信的本地代理。非回环监听会禁用图标代理，即使已开启登录。失败时界面统一显示「图标抓取失败」，具体原因类别可在服务端日志中查看。

### 更新检查

启动时会检查 GitHub 最新正式版。成功结果缓存 12 小时，失败结果缓存 1 小时。网络不可用时程序仍可运行。使用 `--no-update-check` 或设置环境变量 `FOFATOTO_NO_UPDATE_CHECK=1` 可关闭检查。程序只提示新版本，升级时请按[下载说明](#快速开始)替换文件。

## 命令行参数

| 参数 | 说明 |
| --- | --- |
| `query` | 可选的位置参数，使用 FOFA 语法 |
| `--config FILE` | 指定配置路径，适用于 Web 和 CLI |
| `-w`, `--web` | 启动 Web UI。无参数运行时自动进入 |
| `--host HOST` | 默认 `127.0.0.1`。指定后不自动打开浏览器 |
| `--port PORT` | 默认从 17380 开始自动寻找可用端口 |
| `-c`, `--check` | 检查默认账号并退出 |
| `-o`, `--output` | 输出路径，省略时自动生成 |
| `-csv`, `-json`, `-txt` | 选择一种或多种导出格式，默认 CSV |
| `-f`, `--fields` | 以逗号分隔的返回和导出字段，见[字段定制](#字段定制) |
| `--dedup` | 指定参与去重的字段，多个字段用逗号分隔 |
| `-l`, `--limit` | 默认 `100`，接受正整数或 `max`（不限条数）。批量时对每个目标单独生效 |
| `--full` | 请求 FOFA 历史数据 |
| `-b`, `--batch FILE` | 批量输入文件 |
| `-p`, `--placeholder` | 批量占位符，默认 `{}` |
| `-i`, `--icon` | 图标输入，与 `-b` 和 `-w` 互斥 |
| `-v`, `--verbose` | 显示详细查询信息 |
| `--version` | 打印版本并退出 |
| `--no-update-check` | 跳过 GitHub 版本检查 |
| `-h`, `--help` | 显示命令行帮助 |

## 常见问题

| 现象 | 建议 |
| --- | --- |
| 修改了账号，界面没有变化 | 核对启动时打印的配置路径。确认没有同时编辑另一份 TOML 或 JSON，再点「重新读取账号配置」 |
| 查询结束后提示配置读取失败 | 保留当前标签页，修复配置后点「重新读取账号配置」。若凭据和当前请求仍匹配，页面会显示已经取回的结果，无需再次请求平台 |
| 登录后又回到了登录页 | 确认访问地址、浏览器 Cookie 和 `web_auth.secret` 是否变化。密钥轮换后需要重新登录 |
| 提示没有可用的 FOFA 账号 | 只有 Hunter 账号时请选择 Web 即时预览中的 Hunter。FOFA 的 CLI 查询、深度导出和批量模式需要 FOFA 账号 |
| 表格行数和命中数不同 | 检查预览数量、双源合并、「不看」和来源筛选。平台命中数包含本次未返回的记录 |
| 导出文件找不到了 | CLI 查看终端打印的实际路径。Web 后台任务需在服务运行期间及时下载，见[下载期限](#后台导出与下载) |

## 功能展示

以下截图均来自 v1.12.3 的 Web 界面。账号、额度、查询结果和任务进度均为本地模拟数据。点击标题可展开或收起示例。

<details open>
<summary>双平台账号菜单</summary>

在顶栏打开账号菜单，左右两栏分别显示所选账号的额度、状态与有效期。修改配置后，可在右下角重新读取。

![FOFA 和 Hunter 账号并排展示，底部提供重新读取账号配置按钮](docs/images/accounts.png)

</details>

<details>
<summary>Hunter 即时预览</summary>

单独选择 Hunter 时，结果上方显示本次消耗和剩余积分。

![Hunter 预览中的字段选择、积分提示与结果表格](docs/images/hunter.png)

</details>

<details>
<summary>按来源筛选与复制单元格</summary>

点击「双源」后，表格只显示两个平台都返回的 6 条记录。双击「示例门户」后，单元格和复制提示会短暂高亮。

![双源筛选已选中，6 条记录的来源均为双源，右上角显示复制反馈](docs/images/source-filter.png)

</details>

<details>
<summary>语法转换与缓存命中</summary>

首页示例使用 FOFA 语法。切换为等价的 Hunter 语法后，同一份聚合结果可以命中缓存。此时可点「重新查询」，也可在「设置」中查看缓存占用和命中率。

![转换后的 Hunter 语法、转为 FOFA 按钮、缓存命中提示和设置面板](docs/images/cache.png)

</details>

<details>
<summary>字段选择与排序</summary>

点击字段行的「+」展开选取器，蓝色表示已选。拖动上方的字段标签可以调整列顺序。

![聚合预览按核心、服务、归属、证书和时间分组的字段选取器](docs/images/fields.png)

</details>

<details>
<summary>本地排除与结果统计</summary>

用「不看」排除一个值后，当前表格从 10 条变为 7 条，平台总计仍为 10。点击红色标签上的「×」可以恢复。

![FOFA 预览中筛选后的可见条数、独立 IP 和原始总计](docs/images/exclude.png)

</details>

<details>
<summary>窄屏预览与账号切换</summary>

窄屏下，顶栏和表格操作会分行显示，账号菜单改用 FOFA 和 Hunter 两个标签页。

<p align="center">
  <img src="docs/images/mobile.png" width="350" alt="窄屏下的聚合预览、来源筛选和结果表格">
  <img src="docs/images/mobile-accounts.png" width="350" alt="窄屏账号菜单切换至 Hunter，展示账号详情和积分">
</p>

</details>

<details>
<summary>后台导出进度与批量任务下载</summary>

假设预估匹配总量为 1,000 条，数量上限为 800 条。进度按导出目标计算，实际获取比例按预估匹配总量计算。

| 已获取 | 任务进度 | 实际获取比例 |
| ---: | ---: | ---: |
| 500 条 | 62.5% | 50% |
| 800 条，任务完成 | 100% | 80% |

批量任务对每个目标单独应用上限。例如有 3 个目标，每目标上限为 10 条，最多累计获取 30 条。任务完成后，面板显示累计条数、失败数和耗时，并提供 CSV、JSON、TXT 三种下载格式。

</details>

<details>
<summary>图标提取窗口</summary>

![双平台聚合预览中的图标提取对话框](docs/images/icon.png)

</details>

<details>
<summary>Web 登录页</summary>

<p align="center">
  <img src="docs/images/login.png" width="560" alt="启用访问鉴权后的 Web 登录页，访问密钥输入框为空">
</p>

</details>

## 从源码运行

Python 3.11 及以上版本可直接运行 [fofatoto.py](fofatoto.py)。也可以克隆整个仓库，运行测试或自行构建。

```bash
git clone https://github.com/keyblues/fofatoto.git
cd fofatoto
python fofatoto.py --version
python fofatoto.py -w
```

如果系统上的解释器名为 `python3`，请替换命令中的 `python`。Windows 安装了 Python 启动器时也可以使用 `py -3`。

### 使用 uv

仓库包含 [pyproject.toml](pyproject.toml) 和 [uv.lock](uv.lock)。安装 [uv](https://docs.astral.sh/uv/) 后，可在项目目录运行以下命令。

```bash
uv run fofatoto.py --version
uv run fofatoto.py -w
```

### 运行测试

测试使用 Python 标准库和模拟响应，无需真实 API Key。

```bash
python -m py_compile fofatoto.py
python -m unittest test_fofatoto -v
```

## 架构

应用逻辑、HTML、CSS 和 JavaScript 都在 [fofatoto.py](fofatoto.py) 中。测试集中在 [test_fofatoto.py](test_fofatoto.py)。

维护代码前可查阅[架构与设计决策](docs/DESIGN.md)。文档按功能列出账号切换、缓存、额度统计和导出等行为的设计原因、相关测试及待确认的边界情况。

| 组件 | 职责 |
| --- | --- |
| `ConfigManager` | 选择配置文件，为每次 Web 请求提供一致的账号和登录配置 |
| `FofaClient`、`HunterClient` | 各自读取账号信息和平台数据，Web 聚合预览合并两个来源的结果 |
| `FofaWebServer`、`FofaWebHandler` | 提供本地页面、登录、配置重读、预览与后台任务接口 |
| `Exporter` | 处理 CLI 和 Web 后台任务的去重及 CSV、JSON、TXT 文件写入 |
| 浏览器 | 保存每个标签页的账号选择，使用 IndexedDB 缓存预览，按当前筛选条件导出表格 |

## 构建指南

运行源码不需要第三方包。只有编译单文件程序时才需要 Nuitka、zstandard 和对应系统的编译工具。Linux 还需安装 C 编译器、Python 开发头文件和 patchelf。建议使用虚拟环境安装构建依赖。

### 编译命令

**Linux 或 macOS**

```bash
python3 -m venv .venv
.venv/bin/python -m pip install nuitka zstandard
.venv/bin/python -m nuitka --onefile --lto=yes --static-libpython=yes --remove-output --assume-yes-for-downloads --python-flag=no_site,no_docstrings --noinclude-default-mode=nofollow --output-dir=dist --output-filename=fofatoto fofatoto.py
FOFATOTO_TEST_BINARY=dist/fofatoto .venv/bin/python -m unittest test_fofatoto.CliSmokeTest -v
```

**Windows PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install nuitka zstandard
.\.venv\Scripts\python.exe -m nuitka --onefile --lto=yes --remove-output --assume-yes-for-downloads --python-flag=no_site,no_docstrings --noinclude-default-mode=nofollow --output-dir=dist --output-filename=fofatoto.exe fofatoto.py
$env:FOFATOTO_TEST_BINARY = "dist/fofatoto.exe"
.\.venv\Scripts\python.exe -m unittest test_fofatoto.CliSmokeTest -v
Remove-Item Env:FOFATOTO_TEST_BINARY
```

[GitHub Actions 工作流](.github/workflows/build.yml) 会在向 `main` 提交 PR 时执行语法检查和单元测试。手动触发会构建并上传四个平台的产物。推送 `v*` 标签还会检查版本号和更新日志，所有成品通过版本、账号检查参数与中文输出测试后才发布 GitHub Release。

## 许可证

[GNU GPL v3](LICENSE)
