# 抓包手册

目标：从"我去图书馆"的 H5 页面里，把**提交预约**那个请求完整拿出来。

系统地址：`web.traceint.com`（新版 Web 端）→ 后端大概率还是
`wechat.v2.traceint.com/index.php/graphql/` 或 `.../index.php/prereserve/` 这类老接口。
**不要猜，以你抓到的为准。**

---

## 方式一：PC 微信 + 抓包代理（最直观，推荐）

微信 PC 端内置浏览器走系统代理，所以只要系统代理指向抓包工具即可。

1. 装 **Charles**（或 Fiddler / mitmproxy）。以 Charles 为例：
2. `Proxy → SSL Proxying Settings → Add`，Host 填 `*`，Port 填 `443`（或只加 `*.traceint.com`）
3. `Help → SSL Proxying → Install Charles Root Certificate`，装到"受信任的根证书颁发机构"
4. 确认 Windows 代理已指向 `127.0.0.1:8888`（Charles 默认自动设置）
5. **完全退出微信**再重开（托盘右键退出，不是关窗口），否则旧的连接会绕过代理
6. 微信里进入公众号 → 菜单 → 图书馆选座 → 正常走到座位图
7. 在 Charles 左侧按域名过滤 `traceint`，找到 `POST` 且返回里带"成功/预约"的那条
8. 右键该请求 → **Copy cURL Request**（Fiddler 是 `Copy → Copy as cURL`）

注意：微信 PC 端部分版本对内置浏览器做了代理绕过。如果 Charles 抓不到，
换成方式二，或者用 `Proxifier` 把 `WeChatAppEx.exe` / `Weixin.exe` 强制走代理。

---

## 方式二：手机抓包（Android 最省事）

1. 装 **HttpCanary**（或 Reqable / Stream）
2. 按提示装 CA 证书（Android 7+ 需要装到系统证书，或用 VirtualXposed / 免 root 方案）
3. 目标应用选 **微信**，开始抓包
4. 手机上正常走一遍选座流程
5. 在 HttpCanary 里搜 `traceint`，找提交预约的 POST
6. 长按 → **复制链接** / **导出 cURL**

iOS 用 **Stream** 或 **Thor**，同理；iOS 装证书后要在"证书信任设置"里手动信任。

> 微信有证书校验吗？H5 页面一般没有（不是原生 SDK），正常能抓到。
> 如果某个请求显示"证书错误"，说明它走了原生通道，那条路走不通，换方式一。

---

## 方式三：浏览器直接抓（如果支持账号密码登录）

很多学校在 `web.traceint.com` 上除了微信授权，还留了学号/密码登录入口。

1. Chrome 打开 `https://web.traceint.com/`
2. F12 → Network → 勾选 `Preserve log`、`Disable cache`
3. 登录 → 进自习室 → 点座位 → 点"确认选座"
4. 在 Network 里找 `POST`，看 Response 是不是"预约成功"
5. 右键 → **Copy → Copy as cURL (bash)**

好处：能直接在 Console 里试请求、看 `localStorage` 里的 token，调试最快。
如果只允许微信授权登录，此路不通，回到方式一/二。

---

## 要抓的 4 个请求

| # | 请求 | 用途 | 关键信息 |
| --- | --- | --- | --- |
| 1 | 座位图/自习室详情 | 拿座位 ID 列表 | 返回 JSON 里每个座位的 `id`/`key`，以及 `libid`/`areaid` |
| 2 | **提交预约** | 重放的核心 | URL、method、全部 header、body 字段 |
| 3 | 我的预约/用户信息 | 验证 cookie 是否有效 | 返回里有没有你的学号 |
| 4 | 取消预约 | 测试用 | 抢错了能退 |

判断哪个是"提交预约"：点"确认选座"按钮的**同一瞬间**新出现的那条 POST，返回体里通常有
`"code":0` / `"msg":"预约成功"` / `"data":{"id":...}` 之类。

---

## 复制 cURL 的注意点

1. 用 **Copy as cURL (bash)**，不要用 cmd 版（cmd 版的 `^` 换行和转义更麻烦）
2. 如果里面出现 `$'...'` 这种 ANSI-C 引用，把它换成普通单引号，或者直接手改成
   `-H 'cookie: xxx'`
3. 确认 `-H 'Cookie: ...'` 和 `-H 'token: ...'`（如果有）都在
4. 别把 `content-length` 留着——脚本会按新 body 重算，留着会 400
5. 存成 UTF-8 编码的 `reserve.curl`

---

## 抓完之后

打开 `抢座面板.bat`，点 **导入请求** 即可。面板会自动：

- 检查是不是 cURL、是不是图书馆域名、是不是 `libLayout`
- 检查 Cookie 里有没有 `Authorization`
- 通过后写入 `layout.curl` 并刷新房间列表

如果提示"不是 libLayout"，说明复制错请求了，回上面重新找。
