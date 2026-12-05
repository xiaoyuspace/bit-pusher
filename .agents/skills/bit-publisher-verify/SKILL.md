---
name: bit-publisher-verify
description: >-
  比特发布台（bit-publisher）改动后的本地验证与提交流程。Use this skill after modifying
  any Python module or static/ front-end file in bit-publisher, before reporting results
  or committing. Covers isolated backend tests, headless-Chrome UI click tests with
  mocked APIs, Windows sandbox workarounds, and the commit/push convention.
---

# 比特发布台验证流程

所有命令在仓库根目录 `bit-publisher/` 下执行，Python 一律使用 `.venv\Scripts\python.exe`。

## 1. 静态检查（沙箱内）
- `.venv\Scripts\python.exe -m py_compile <改动的 .py 文件>`
- `node --check static\app.js`
- 仅代表语法正确，**不代表功能可用**。

## 2. 后端测试（沙箱内）
- 运行 [backend_smoke_test.py](./scripts/backend_smoke_test.py)：
  `.venv\Scripts\python.exe .agents\skills\bit-publisher-verify\scripts\backend_smoke_test.py`
- 隔离方式：脚本把 `store.DATA` / `store.DB` 指向临时目录后调用 `store.init()`，并把
  `drivers.bitbrowser.API` 指向 `http://127.0.0.1:9` 模拟比特浏览器离线；不触碰真实 `data/`，不访问外网。
- HTTP 路由用内存构造 `server.Handler` 并替换 `send()` 调用，无需监听端口。
- 新增接口或数据表时，在脚本里补对应断言。
- 成功标志：最后一行输出 `ALL_TESTS_PASSED`。

## 3. 界面点击测试（改了 static/ 必做，需沙箱外）
- 运行 [ui_smoke_test.py](./scripts/ui_smoke_test.py)，`BypassSandbox: true`（沙箱内启动 Chrome 会卡住无输出）。
- 原理：`pw.chromium.launch(channel='chrome', headless=True)` + `page.route('http://127.0.0.1:8766/**')`
  直接返回 `static/` 文件和模拟的 `/api/*` JSON，只读本地文件，不连外网。
- 必须覆盖：每个导航分区可切换、每个新增按钮点击后有预期变化；脚本收集 `pageerror` 和
  `console.error`，有任何一条即判失败。
- 新增可点击元素时，把它加入脚本的点击清单；新增 `/api/*` 读取接口时，在 `MOCKS` 中补模拟数据。
- 注意：上一步打开的 `<dialog>` 要先关闭，否则会遮挡后续点击。
- 成功标志：最后一行输出 `UI_TESTS_PASSED`。

## 4. 涉及本机套接字的测试（需沙箱外）
- 沙箱内回环 `connect` 会报 `WinError 10013`。代理转发桥等回环测试单独用 `BypassSandbox: true` 运行，且只连 `127.0.0.1`。
- 改了 `drivers/proxy_bridge.py` 时运行 [bridge_loopback_test.py](./scripts/bridge_loopback_test.py)，成功标志 `BRIDGE_TESTS_PASSED`。

## 5. 提交与推送
- `git status -su` 核对：只提交本次改动；`data/`、`.venv/`、凭据文件不得出现。
- 提交在沙箱内执行；`git push` 单独一条命令并使用 `BypassSandbox: true`，普通推送，禁止 `--force`。

## 6. 汇报
- 分别列出：静态检查 / 后端测试 / 界面点击测试 / 未验证项（如真实账号发帖、线上接口）。
