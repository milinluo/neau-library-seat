# 东农 · 图书馆抢座面板

面向东北农业大学"我去图书馆"（traceint）系统的图形界面抢座工具：满座时自动盯着，有人退座就几秒内抢下。

## ⚠️ 免责与合规

- 仅供学习 HTTP / GraphQL 接口原理，以及预约你自己要坐的座位
- 脚本抢座可能违反学校规定，导致取消预约、通报等，**风险自负**
- 严禁代抢、收费、多账号刷座、压测接口
- `*.curl` 是登录票据（等同账号密码），不要提交、不要分享
- 详见 [LICENSE](LICENSE)

## 自习室对照

学校 ID（schId）：`20380`；房间列表启动时自动拉取，无需手填。

| 自习室 | lib_id | 座位数 |
| --- | --- | --- |
| 140 自习室（一楼） | 126493 | 196 |
| 212 自习室（二楼） | 126500 | 400 |
| 325 自习室（三楼） | 126507 | 400 |
| 334 自习室（三楼） | 126514 | 260 |
| 413 自习室（四楼） | 126521 | 400 |
| 419 自习室（四楼） | 126528 | 96 |
| 423 自习室（四楼） | 126535 | 260 |
| 515 自习室（五楼） | 126542 | 400 |
| 五楼走廊自习区 | 126549 | 92 |
| 521 自习室（五楼） | 126556 | 96 |
| 524 自习室（五楼） | 126563 | 212 |
| 棘园三楼教工餐厅自习室 | 126765 | 120 |

> 部分未开放的房间会显示全部可选，不要勾选，否则抢了也约不上。

## 功能

- 图形界面：房间勾选、座位图（带座位号）、图例、日志，全部鼠标操作
- 自动拉取自习室列表、座位数与开放状态，可多选房间蹲守
- 座位图：绿=可选、蓝=已预约、红=使用中、橙=暂离；滚轮查看，点格子加入目标座位
- 可指定座位号，或按靠边 / 两连座等偏好过滤；不符合偏好的空位只记日志、不抢
- 自动抓包：一键装临时证书、开本地代理、截获请求并导入；也可粘贴 Charles 的 cURL 手动导入
- 登录状态倒计时，过期变红；停止即时生效

## 原理

选座页是 H5，所有请求走同一接口：

```
POST https://wechat.v2.traceint.com/index.php/graphql/
```

按 `operationName` 区分操作，身份靠 Cookie 里的 `Authorization`（JWT，有效期约 1.5 小时）。程序轮询 `libLayout` 查询座位状态，发现可选座位后提交 `reserueSeat`。查询语句固定，只需抓一条 `libLayout`，预约请求由程序用同一 cookie 自动拼出。

## 环境要求

- Windows 10 / 11，Python 3.8+（开发用 3.11，安装时勾选 Add Python to PATH）
- 抓包可用 Charles 或 mitmproxy；手机微信用于打开公众号选座页
- 无需 `pip install`，全部使用 Python 标准库

## 快速开始

入口：双击 `抢座面板.bat`；也可在 Releases 下载打包好的 exe（约 25 MB）。

1. 下载解压到任意目录
2. 获取登录态（二选一）：
   - **自动抓包（推荐）**：双击 `抢座面板.bat` → 点"自动抓包" → 在微信公众号打开选座页，程序自动装证书、开代理、截获并导入
   - **Charles**：按 [capture.md](capture.md) 抓 `operationName=libLayout` 的请求，Copy cURL Request，回到面板点"导入请求"
3. 标题栏显示"登录有效至 … · 用户 …"即成功；过期需重抓（票据约 1.5 小时有效）
4. 勾选自习室 → 填座位号或选偏好 → 点"开始等待空位"

> 自动抓包会向当前用户的受信任根证书装一个临时 CA（无需管理员），结束后自动还原代理；清理见文末。

## 配置

`config.json` 首次运行从 `config.easy.json` 生成，主要字段：

| 字段 | 说明 |
| --- | --- |
| `layout_curl_file` | 抓包文件，默认 `layout.curl` |
| `lib_id` | 默认自习室 ID |
| `prefer_names` | 默认目标座位号 |
| `watch.interval_ms` | 轮询间隔，默认 3000 |
| `watch.duration_min` | 单次等待时长，默认 30 |
| `detect` | 成功/失败/冷却/登录失效关键字 |
| `log_dir` | 日志目录 |

## 常见问题

- **`access denied` / `40001`**：票据过期，重抓 `libLayout` 后导入。
- **`DNS_PROBE_POSSIBLE`**：校园 DNS 解析不了该域名；面板有公共 DNS 兜底，浏览器可改 DNS `223.5.5.5`。
- **开始后没反应**：全馆满座属正常，需等有人退座，先看日志。
- **退座后 5 分钟不可选**：学校冷却规则，程序会等待并自动继续。
- **已有预约**：一个账号同时只能一个预约，需先取消（注意 5 分钟冷却）。
- **换账号**：用新账号重抓 `libLayout` 导入即可。
- **抓包时其他软件报证书错误 / 断网**：几十秒内只有 traceint 被解密，其余透传；结束后自动还原。
- **会被封号吗**：有风险。建议 3~5 个房间、间隔 1~3 秒，不要多账号、代抢。

## 项目结构

| 文件 | 作用 |
| --- | --- |
| `gui.py` | 图形界面主程序（tkinter） |
| `sniper.py` | 请求模板解析、DNS 兜底、连接复用、结果判定 |
| `proxy.py` | 极简 MITM 代理，只解密 traceint，其他透传 |
| `autocapture.py` | 自动抓包流程（证书 → 代理 → 等待 → 还原） |
| `winproxy.py` | 证书安装、系统代理读写（仅当前用户） |
| `paths.py` | 源码 / 打包两种运行方式的路径解析 |
| `cleanup.py` | 卸载清理：删证书、修代理、可选清票据与日志 |
| `selftest.py` | 离线自检 |
| `config.easy.json` / `config.example.json` | 配置模板 |
| `小白版.md` | 图文教程 |
| `capture.md` | 抓包手册 |
| `抢座面板.bat` | 启动入口 |

> 座位图运行时实时拉取；`seats_*.json` 为本地缓存，不随仓库分发。`certs/`、`*.curl`、`config.json`、`logs/` 均已在 `.gitignore` 排除。

## 技术细节

- GraphQL 操作：`libs`/`libLayout`（房间/座位图）、`libRule`（规则）、`reserueSeat`（提交预约）、`reserveSeat`（另一预约接口）、`recordSettingSeat`/`blueSign`（常用座位/签到）
- 座位状态：0 非座位，1 可选，2 已预约，3 使用中，4 暂离；`type=1` 才是座位
- `Authorization` 为 JWT，`expireAt` 约登录后 1.5 小时，无法续期，过期只能重抓

## 安全与隐私

- 项目不收集任何数据，所有请求只发往学校图书馆服务器
- `layout.curl` 等含登录票据，不要提交或分享；仓库不含 `certs/ca.key` 私钥
- 临时 CA 默认保留；清理：`certutil -user -delstore Root <CA指纹>`（指纹：`(Get-PfxCertificate certs\ca.cer).Thumbprint`）

## 打包 exe

```powershell
pip install pyinstaller
python -m PyInstaller --noconfirm --clean --windowed --onedir ^
  --name 抢座面板 --add-data "certs;certs" gui.py
```

产物在 `dist\抢座面板\`（约 25 MB）。`config.json`、`layout.curl` 首次运行自动生成，不打包进去。

## 卸载清理

面板右下角"清理并退出"，或双击 `卸载清理.bat`；彻底清理票据和日志：

```powershell
python cleanup.py --purge
```

程序不写注册表、不装服务、不自启动，删除整个文件夹即可。

## 协议

[MIT](LICENSE)，附带使用须知。请遵守学校规章制度。
