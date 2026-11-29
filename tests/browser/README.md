# 真实浏览器回归

使用独立 Chromium 配置，仅访问本机工作台，不连接日常 Chrome。依赖仅用于开发测试，不打入应用。需要项目 Python 3.10+、Node 20+ 和与锁定 Playwright 版本匹配的 Chromium。以下命令从仓库根目录开始；可用 `COMIC_PYTHON` 指定 Python，默认使用仓库 `.venv/bin/python`。

```sh
npm ci --prefix tests/browser
cd tests/browser
PLAYWRIGHT_SKIP_BROWSER_GC=1 npx playwright install chromium
npm run test:synthetic
```

一键入口使用新建临时库、真实应用接口及合成后台；没有真实模型调用。夹具启动 30 秒、单场景 60 秒、Playwright 测试阶段 5 分钟上限。结果在本目录忽略的 `test-results/`，合成库位置在结束时显示。失败报告应保留后再重跑。

验收指定安装包时，先用该包的启动脚本和 `COMIC_DATA_ROOT` 启动隔离库，再设置 `COMIC_BROWSER_ROOT`（绝对路径）、`COMIC_BROWSER_WORK`（作品 ID）执行 `npm test`。设置 `COMIC_BROWSER_HEADED=1` 可显示专用浏览器窗口；默认无头运行。仅当显式设置 `COMIC_BROWSER_MUTATE=isolated` 才会操作候选、文案与退出；日常默认库拒绝此模式。文案生成只在合成模式运行。

报告包括图片下载与 ZIP 字节一致性、桌面与 390px 布局、候选采用、文案编辑和重载、退出。合成场景还覆盖文案生成、分别选择、编辑新候选，核对生产调用账本不变。既有 Python 测试继续负责页码、换行、空检查、指定页保护和额度恢复等状态分支。

截图与 ZIP 可能包含作品内容，只留本地，不提交。关闭 trace 避免记录鉴权请求。真实安装仍需从日常入口打开，退出并重开；不要用合成测试替代用户入口确认。
