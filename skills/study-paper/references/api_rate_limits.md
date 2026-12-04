# 外部学术 API 速率限制与合法获取策略 (API Rate Limits & Lawful Access)

`scripts/paper_fetch.py` 内置跨进程文件锁限流器（基于系统临时目录锁文件与 `time.monotonic()`），所有外部请求必须经由该脚本执行，不得在对话中手动拼接 `curl` 绕过限流。

---

## 一、各服务官方速率限制

| 服务 | 默认限流策略 | 说明与来源 |
| :--- | :--- | :--- |
| **arXiv API** (`export.arxiv.org`) | **1 请求 / 3 秒**（`interval = 3.0s`），严格**单连接串行** | arXiv API Terms of Use 规定全局所有脚本合计不超过每 3 秒 1 次且同时仅 1 条连接；`paper_fetch.py` 在整个请求期间持有文件锁以确保跨进程严格串行。 |
| **OpenAlex API** (`api.openalex.org`) | **5 请求 / 秒**（`interval = 0.2s`） | 无 Key 默认按 IP 共享 **$0.10/天** 额度；免费申请 `OPENALEX_API_KEY` 后提升至 **$1.00/天**。注意：单体查询 `GET /works/<id>` **免费（$0）**，列表过滤 `$0.10/千次`，关键词搜索 `$1.00/千次`，Content PDF 下载 `$0.01/次`。 |
| **Crossref REST API** (`api.crossref.org`) | 匿名 **1 请求 / 秒**；Polite Pool **0.35s 间隔**（约 2.8 req/s） | 官方文档：Public 池列表查询 1 req/s（单查 5 req/s）；提供 `USER_EMAIL` 进入 Polite Pool 后单查可达 10 req/s、列表 3 req/s。脚本发送 `mailto` 与规范 `User-Agent`。 |
| **其他合法 OA 端点**（Europe PMC / Unpaywall / OA PDF 直链） | **1 请求 / 秒**（`interval = 1.0s`） | 保守限流，防止触发出版社或镜像站点防护。 |

---

## 二、可选环境变量 (`~/.env`)

脚本完全支持**零配置直接运行**；若用户希望提高开放获取（OA）PDF 下载成功率与额度，可在个人环境或 `~/.env` 中添加以下可选变量（均非强制）：

- `OPENALEX_API_KEY`：在 OpenAlex 官网账户设置免费生成，用于解锁每日 $1 额度与 `content.openalex.org` 缓存 PDF 下载。
- `USER_EMAIL`：用于进入 Crossref Polite Pool 以及调用 Unpaywall API（`api.unpaywall.org`）查找合法 OA 版本。

> 注意：严禁在仓库文件或日志中硬编码或回显用户的 `OPENALEX_API_KEY`。

---

## 三、错误处理与合法性边界

| HTTP 状态码 / 情形 | 脚本处理策略 | Agent 应对动作 |
| :--- | :--- | :--- |
| **HTTP 429**（含 `Plan upgrade required`） | 立即中止并抛出 `RateLimitError`（不无效重试） | 向用户如实说明为付费计划受限特征，跳过该检索途径 |
| **HTTP 429**（普通限流 / 额度耗尽） | 读取 `Retry-After` 或指数退避（2s, 4s）重试最多 2 次，仍失败则抛出 `RateLimitError`（含 URL 与限流值） | 若因无 `OPENALEX_API_KEY` 耗尽共享额度，可提示用户配置免费 Key，或请其直接提供本地 PDF |
| **HTTP 5xx / 网络瞬断** | `1s → 2s → 4s` 指数退避重试，日志输出至 `stderr` | 若持续超时，改用已有局部源或请用户提供 PDF |
| **非法响应伪装成 `.pdf`**（HTML 付费墙 / 0 字节文件） | `validate_pdf_file` 检测前 1024 字节无 `%PDF-` 头，自动删除临时文件并继续尝试下一合法源 | 全部合法候选均失败时，脚本返回 `status: "pdf_unavailable"`；Agent **必须停下来向用户索要 PDF** |
| **影子库 / 绕过付费墙** | **绝对禁止** | 绝不使用 sci-hub、libgen、反爬绕过或非 OA 批量抓取 |
