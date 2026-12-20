# Nexus Intelligence Agent (NIA)

<p align="center">
  <strong>私有化的智能爬虫与情报分析系统</strong><br/>
  自主爬取 Agent · 混合检索 RAG · 采集即知识库 · 全栈本地运行
</p>

[![CI](https://github.com/zgy0715/Nexus-Intelligence-Agent-zgy/actions/workflows/ci.yml/badge.svg)](https://github.com/zgy0715/Nexus-Intelligence-Agent-zgy/actions/workflows/ci.yml)
[![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=white)](https://reactjs.org/)
[![Vite](https://img.shields.io/badge/Vite-8-646CFF?logo=vite&logoColor=white)](https://vitejs.dev/)
[![Tailwind](https://img.shields.io/badge/Tailwind-4-06B6D4?logo=tailwindcss&logoColor=white)](https://tailwindcss.com/)
[![shadcn/ui](https://img.shields.io/badge/shadcn/ui-Radix-000)](https://ui.shadcn.com/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.109-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Redis](https://img.shields.io/badge/Redis-5+-DC382D?logo=redis&logoColor=white)](https://redis.io/)
[![MySQL](https://img.shields.io/badge/MySQL-8-4479A1?logo=mysql&logoColor=white)](https://www.mysql.com/)
[![ECharts](https://img.shields.io/badge/ECharts-6-AA344D)](https://echarts.apache.org/)
[![DeepSeek](https://img.shields.io/badge/DeepSeek-V3-4D6BFE)](https://platform.deepseek.com/)
[![Ollama](https://img.shields.io/badge/Ollama-辅助模型-000?logo=ollama&logoColor=white)](https://ollama.com/)

---

## 这是什么

NIA 是一个**运行在你自己电脑上**的智能爬虫 + 情报问答系统。给它一个目标和几个种子 URL，Agent 会自主规划爬哪些页、跟随哪些链接、何时停止；抓到的每一页**实时入库并建立检索索引**，随后就能用自然语言对采集内容做**流式问答（带来源引用）**。

与商业爬取 SaaS 的区别：**正文在本地存储、逻辑开源可改、本地辅助模型无 API 成本**。它不追求在反爬对抗上超越商业产品，而是提供它们给不了的「私有化 + 采集即知识库」闭环。

使用 DeepSeek / OpenAI / Qwen 等云端模型时，任务、问题和相关网页正文会发送给所选模型服务商；本地存储不代表推理数据不出本机。

## 核心特性

- **🤖 自主爬取 Agent**：原生 tool-calling 多步循环。上下文滚动压缩（长任务不爆窗口）、同批工具并行执行、Pydantic 类型化工具注册表、三维预算（页面/步数/token）、无进展检测强制收尾、领域记忆（同站点经验注入）
- **⚡ 并发爬取引擎**：异步抓取 + trafilatura 正文密度提取 + 抓取/提取流水线重叠 + HTML 磁盘缓存 + 锚文本相关性打分 + SSRF 纵深防御 + robots/限速礼貌抓取
- **🔀 混合检索问答**：BM25Plus（jieba）+ 向量双路召回 RRF 融合 + 辅助模型查询改写 + 可选交叉编码重排 + 流式 SSE 输出（来源引用先行）
- **🧠 双模型路由**：主力模型（DeepSeek，推理/报告）+ 本地辅助模型（Ollama，摘要/改写，零 token 成本），运行时健康探测、离线自动回退——模型角色在 UI 全程可视化（侧边栏状态卡、时间线事件徽章、问答链路行）
- **📡 事件溯源可观测**：Agent 事件写 Redis Stream，SSE 断线续读（Last-Event-ID），**历史运行一键回放**；Redis 3.x 自动降级纯内存
- **🎨 现代前端**：React 19 + Vite 8 (Rolldown) + Tailwind 4 + shadcn/ui（Radix）+ motion 动效；暗色高级感（光晕/玻璃/发光 CTA）、指令台布局、爬取过程流光进度条 + 数字滚动 + 结果行滑入、Ctrl+K 命令面板、明暗主题全局一致过渡

## 技术点（有代码佐证）

| 模块 | 技术点 |
|---|---|
| `agent/agent.py` | tool-calling 循环的消息序列合法性处理（finish/取消回填全部 tool 消息）、预算与无进展收尾、协作式取消 |
| `agent/context.py` | CJK 启发式 token 估算、工具结果按字段结构化截断、历史步骤组滚动压缩（保持消息序列合法） |
| `ai/llm_client.py` | OpenAI 兼容多 Provider、指数退避重试、宽松 JSON 解析（不误伤 URL）、辅助模型路由与 qwen3 think 模式关闭 |
| `crawler/fetcher.py` | SSRF 逐跳校验、流式字节上限防解压炸弹、Retry-After、单域名限速 |
| `crawler/parser.py` | trafilatura 正文密度提取（lxml 兜底）、JSON-LD/OpenGraph 元数据、锚文本 |
| `rag/bm25.py` | jieba + BM25Plus（修复 BM25Okapi 小语料 IDF 为负的坑）、增量索引 |
| `rag/rag_engine.py` | 双路召回 RRF 融合、RAG_THRESHOLD 过滤 + BM25 top-5 豁免、流式答案 |
| `rag/vector_store.py` | FAISS IndexIDMap2 O(1) 删除、Windows 非 ASCII 路径 serialize 读写 |
| `api/agent.py` | 事件总线（内存 + Redis Stream 双模）、seq/Last-Event-ID 续读、历史回放 |

## 架构

```
浏览器 (React 19 + shadcn/ui + motion)
   │  REST / SSE
   ▼
FastAPI (单进程)
   ├─ Agent 内核 ── tool-calling ── 主力模型 (DeepSeek)
   │       │                        辅助模型 (Ollama, 摘要/改写)
   │       └─ on_page ──┐
   ├─ 爬取引擎 ─────────┤
   │                    ▼
   │        crawled_data (MySQL) + RAG 索引 (FAISS + BM25) + 提取缓存 (Redis)
   │                    │
   └─ 问答 / 监控 / 设置 ◀─ 混合检索 (RRF) + 流式答案
```

## 快速开始

```bash
# 0) 前置：Node 24.15+（建议 nvm use）/ Python 3.11+ / Redis 5+ / MySQL 8（Redis 3.x 可用但事件回放降级）
#    可选：Ollama + qwen3:8b（辅助模型；不装则自动回退主模型）

# 1) 后端依赖
cd backend && pip install -r requirements.txt

# 2) 前端依赖
cd ../frontend && npm ci

# 3) 配置（模板在 backend/.env.example，注意不在根目录）
cd ../backend && copy .env.example .env
#    编辑 .env：填 DEEPSEEK_API_KEY、改 MYSQL_URL、加 HF_ENDPOINT=https://hf-mirror.com

# 4) 建库（MySQL 中执行一次）
#    CREATE DATABASE nia CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

# 5) 初始化表 + 自检
python -c "from nia.storage.database import DatabaseManager; DatabaseManager().init_db(); print('OK')"
python verify.py          # 退出码 0 = 可启动

# 6) 启动（两个终端）
#    backend:  python -m uvicorn nia.api.app:app --port 8000
#    frontend: cd frontend && npm run dev
#    打开 http://localhost:5173
```

JS 渲染（抓重 JS 站点时勾选）：`python -m playwright install chromium`

## 关键配置（backend/.env）

| 变量 | 默认 | 说明 |
|---|---|---|
| `DEEPSEEK_API_KEY` | — | 主力模型 Key（必填） |
| `MYSQL_URL` | `mysql+pymysql://root:…@localhost:3306/nia` | 按本机账号修改 |
| `HF_ENDPOINT` | — | 国内必填 `https://hf-mirror.com`（embedding 模型下载） |
| `AUX_LLM_PROVIDER` / `AUX_LLM_MODEL` | `ollama` / `qwen3:8b` | 辅助模型；留空禁用 |
| `RAG_HYBRID` / `RAG_THRESHOLD` | `true` / `0.3` | 混合检索开关与相关度阈值 |
| `RAG_QUERY_REWRITE` | `true` | 查询改写（走辅助模型） |
| `RERANK_MODEL` | 空 | 设 `BAAI/bge-reranker-base` 开启重排（约 1GB） |
| `CRAWL_HTML_CACHE_TTL` | `86400` | HTML 磁盘缓存秒数（0 禁用） |
| `AGENT_CONTEXT_TOKEN_BUDGET` | `24000` | Agent 上下文压缩阈值 |
| `API_AUTH_TOKEN` | 空 | 设置后所有 `/api/*` 需带 `X-API-Token` |
| `CRAWL_PROXY_URL` | 空 | 可选 HTTP(S) 代理，如 `http://127.0.0.1:7890`；留空直连 |
| `INDEX_ASYNC` | `true` | 采集落库后后台建立向量/BM25 索引；可在数据页重试失败项 |
| `RAG_STRICT_THRESHOLD` | `0.42` | 「仅基于知识库」严格证据阈值，低于它视为证据不足 |
| `RAG_MAX_PER_SOURCE` | `2` | 同一来源最多占用的检索结果条数 |

完整配置见 `backend/.env.example`，运维细节见《运行步骤.md》。

## API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/agent` | 启动自主 Agent |
| GET | `/api/agent` · `/api/agent/{id}` | 运行列表 / 单次运行详情 |
| GET | `/api/agent/{id}/stream` | SSE 事件流（Last-Event-ID 断线续读） |
| GET | `/api/agent/{id}/events` | 历史运行回放 |
| POST | `/api/agent/{id}/cancel` | 取消 |
| POST | `/api/crawl` / `/api/crawl/batch` | 单 URL / 批量·整站爬取 |
| GET | `/api/crawl/results` · `/{task_id}/progress` | 结果分页 / SSE 进度 |
| DELETE | `/api/crawl/{task_id}` | 删除任务及其全部数据（含向量/BM25 清理） |
| POST | `/api/crawl/batch/{id}/cancel` | 取消批量任务 |
| GET | `/api/crawl/batch/{id}/stream` | 批量 SSE 进度（支持 `after` / Last-Event-ID 续传） |
| GET | `/api/tasks` · `/api/tasks/{id}` | **统一任务中心**：Agent / 批量 / 单页任务列表与详情（重启中断识别） |
| GET | `/api/tasks/{id}/events` | 统一事件回放（分页；事件过期回退保存的报告与快照） |
| POST | `/api/tasks/{id}/retry` | 按原任务保存的配置重试（新任务记录 `retry_of`） |
| POST | `/api/tasks/{id}/cancel` | 统一取消（Agent / 批量 / 单页按检查点停止） |
| GET/POST/PATCH/DELETE | `/api/projects` · `/api/projects/{id}` | 项目/知识库 CRUD（个人版多主题隔离，默认 `default`） |
| GET/POST/PATCH/DELETE | `/api/topics` · `/api/topics/{id}` | 主题订阅（网页/RSS 来源、周期、关键词、报告模板） |
| POST | `/api/topics/{id}/run` | 立即执行主题采集，完成后生成报告 |
| GET | `/api/topics/{id}/reports` · `/{report_id}` · `/{report_id}/export` | 报告列表 / 详情 / 导出 Markdown·JSON |
| POST | `/api/query` · `/api/query/stream` | 问答 / **流式问答**（多轮上下文） |
| GET/DELETE | `/api/query/history` | 聊天历史 |
| GET | `/api/data` · `/api/data/{id}` | 数据浏览（详情含 raw_html） |
| GET | `/api/data/stats` · `/api/data/export/preview` | 知识库统计（含索引状态）/ 导出数量预览 |
| GET | `/api/data/export?format=json\|csv&...` | 按筛选条件导出（超 5000 条明确报错不截断，CSV 防公式注入） |
| GET | `/api/data/{id}/versions` | 正文/字段版本对比 |
| PATCH/POST | `/api/data/{id}/extracted` · `/reextract` · `/reindex` | 人工修正字段 / 重新提取 / 单文档重建索引 |
| POST | `/api/data/reindex-failed` | 只重试失败/待处理索引 |
| GET | `/api/monitor/stats` · `/domains` · `/timeseries` · `/alert` | 监控统计 |
| GET | `/api/monitor/graph` · `/cost` · `/changes` · `/heatmap` | 爬取图谱 / token 成本 / 站点变更 / 活跃度热力图 |
| GET/POST/PATCH/DELETE | `/api/schedules` | 定时采集 CRUD |
| POST | `/api/schedules/{id}/run` | 立即执行定时任务 |
| GET | `/api/settings/config` · `/status` · `/setup` | 配置、服务状态与首次配置引导清单 |
| POST | `/api/settings/network-diagnose` | 分层网络诊断（安全校验/DNS/TCP/TLS/HTTP/代理） |
| POST | `/api/admin/reindex` | 全量重建向量 + BM25 索引 |
| GET | `/api/health` · `/api/ready` | 存活 / 就绪探针 |

## 使用建议

1. **Agent 页**：目标 + 种子 → 启动 → 看实时时间线（每个事件标注产生它的模型）→ 报告生成 → 「历史运行」可回放
2. **批量爬取页**：指令台填 URL → 爬取中顶部流光进度 + 计数滚动 → 抓取即入库可问答
3. **语义问答**：基于全部已采集内容流式作答，来源可溯
4. **数据浏览**：JSON 树 / 正文 / 原始 HTML 沙箱预览
5. **任务中心**（`/tasks`）：统一查看 Agent / 批量 / 单页 / 定时主题任务；`/tasks/{id}` 刷新或切页后可恢复快照、续接实时事件，事件过期仍可看报告，并可复制配置、取消或按原配置重试
6. **主题订阅**（`/topics`）：新建「AI 产品更新」等主题（网页/RSS 来源）→ 立即/周期采集 → 内容变化检测 → 带引用情报报告 → Markdown/JSON 导出
7. **语义问答**：按当前知识库检索；会话隔离、仅基于知识库（无证据明确说明）、段落级来源引用可点开原文高亮
8. **数据浏览**：按域名/任务/索引状态筛选、导出前确认数量、字段证据与人工修正、版本对比、失败索引重试
9. **任务监控**：14 天任务量/成功率时间序列 + 域名分布

> **部署边界（个人版）**：单用户单实例部署，可选 `API_AUTH_TOKEN`；同一实例内用「知识库/项目」隔离数据、任务、会话与主题，不提供多用户注册登录。多人协作需要额外的用户/角色/权限模型。

## 生产部署

前端 `npm run build` 后设 `STATIC_DIR` 指向 `frontend/dist`，FastAPI 同端口托管 SPA；公网务必设置 `API_AUTH_TOKEN` 并收紧 `CORS_ORIGINS`。

## 测试与 CI

后端自带离线单元测试（不依赖 MySQL / Redis / DeepSeek / 外网 DNS）：

```bash
cd backend && python -m pytest        # 123 项：采集管线 / API 错误与事件续传 / 统一任务恢复重试 / 项目隔离口径 / 项目与导出 / 字段Schema证据 / RSS / 主题报告 / 幂等 / 异步索引 / SSRF / 上下文压缩 / Agent 集成 / BM25
python verify.py                      # 端到端自检（依赖 + RAG 冒烟 + 基础设施连通性）
python scripts/e2e_check.py           # 29 项全模块在线检验（需服务在跑 + API Key：Agent 实跑/问答/导出/定时/取消/图谱/成本）
```

前端：`npm test`（41 项离线回归，涵盖问答异常/停止、任务状态与恢复、主题订阅、命令面板、移动导航与错误提示）· `npm run check`（tsc）· `npm run lint` · `npm run build`。
CI（`.github/workflows/ci.yml`）自动跑：后端 pytest + 前端测试/tsc/eslint/build，全绿才算通过。

产品体验审查、本次修复和下一阶段的建议见 [产品审查报告](docs/product-review.md)。
真实环境全链路验收（隔离库 `nia_e2e` + 真实 MySQL/Redis/DeepSeek/Embedding）结果见 [docs/acceptance-record.json](docs/acceptance-record.json)，RAG 评测结果见 [docs/eval-report.json](docs/eval-report.json)。可复跑：

```bash
# 0) 建隔离库，验收不污染正式库 nia
mysql -u root -p -e "CREATE DATABASE IF NOT EXISTS nia_e2e DEFAULT CHARACTER SET utf8mb4"
# 1) 用隔离库启动后端；启动时自动建表/补列（无需手工迁移）
cd backend
MYSQL_URL="mysql+pymysql://root:<密码>@127.0.0.1:3306/nia_e2e?charset=utf8mb4" \
  FAISS_INDEX_PATH="./data/faiss_e2e" \
  python -m uvicorn nia.api.app:app --host 127.0.0.1 --port 8010
# 2) 全链路验收（一键采集→索引→Agent→RAG→导出→主题报告→项目隔离）
python scripts/acceptance_check.py --base http://127.0.0.1:8010 --out ../docs/acceptance-record.json
# 3) 中文 RAG 评测（直接读库，必须用与验收相同的 MYSQL_URL / FAISS_INDEX_PATH，
#    否则会读到未迁移的正式库，出现 Unknown column 'project_id' 且指标全为 0）
MYSQL_URL="mysql+pymysql://root:<密码>@127.0.0.1:3306/nia_e2e?charset=utf8mb4" \
  FAISS_INDEX_PATH="./data/faiss_e2e" \
  python scripts/eval_rag.py --qa eval/qa_sample.json --project <验收项目ID> --with-answers --out ../docs/eval-report.json
```

### 数据库迁移与备份恢复

- 启动时 `DatabaseManager.init_db()` 自动建表并为既有表补齐新增列（`project_id`、`index_status` 等，旧数据归属 `default` 项目），幂等可重复执行，不删除数据。
- 备份：`mysqldump -u root -p --single-transaction --routines --triggers nia > nia-backup.sql`；向量索引在 `backend/nia/_data/faiss/`（或 `FAISS_INDEX_PATH`）。
- 恢复：新建库并导入 SQL 后启动后端；索引损坏/换模型时调用 `POST /api/admin/reindex` 或数据页重试失败索引。

## Roadmap

- **后续可选增强**：接独立 worker 进程执行持久队列（当前为进程内统一队列 + 重启中断恢复）、验证码识别接线、只读分享页
- **验证码识别接线**：`nia/captcha/` 已完整实现（ddddocr 本地 OCR + 多模态 VL 模型，支持文字/滑块/点选，识别结果按图片哈希缓存 Redis），尚未接入爬取流程 —— 计划以「JS 渲染遇验证码 → 自动识别 → 回填」的钩子形式接入。
- **只读分享页**：报告/大屏生成公开只读链接，便于分享分发。

## 更新日志

### 2026-12-20 — v2.2.1：全功能实操测试后的隔离一致性收尾

- **项目隔离口径补齐**：任务详情/事件/取消/重试按当前知识库校验归属（跨项目统一 404，不泄露存在性）；监控 `stats/domains/alert/timeseries/graph/cost/changes/heatmap` 全部按 `X-Project-Id` 过滤并返回 `project_id`；活跃任务数也按项目统计
- **导航可发现性**：命令面板补「任务中心」「主题订阅」；窄桌面（<1024px）改用抽屉导航，水平导航保留滚动条，不再把「任务监控」「系统设置」藏在没有提示的裁切区
- **工程**：所有 Redis 连接显式 `protocol=2`，消除 RESP3→RESP2 回退警告与模块命令解析器不适配隐患
- **回归**：离线后端 123 项 / 前端 41 项；真实环境验收 16/16、中文 RAG 评测 Recall@K/MRR/覆盖率/答案正确率 1.0；跨项目详情 404、监控统计按项目分化、Redis 警告 0 条均实测确认

### 2026-12-20 — v2.2：全链路闭环（项目隔离 / 异步索引 / 主题订阅 / 真实环境验收）

- **项目/知识库隔离（个人版）**：新增 `projects` 表与顶部切换器；文档、任务、问答会话/历史、定时采集、主题订阅均带 `project_id` 并服务端过滤；旧数据自动归属 `default`
- **问答**：独立会话（`session_id`）、会话列表/清空、`knowledge_only` 仅基于知识库模式（严格证据阈值，无证据明确说明不编造）、段落级来源引用与原文高亮、复制回答、“检索分数”措辞
- **异步索引**：采集落库立即返回，后台线程构建向量/BM25；`index_status`（pending/indexing/indexed/failed）+ 失败原因 + 单文档/批量失败重试（幂等不产生重复向量）；启动恢复未完成索引
- **结构化提取**：字段 Schema（name/type/required/description/example）+ 类型校验 + 字段证据片段；数据详情可人工修正（记入 `data_versions`）或按原指令重新提取
- **任务与并发**：`Idempotency-Key` 防重复创建/扣费；Agent/批量/单页/定时共享 `MAX_CONCURRENT_CRAWLS` 并发预算；单页爬取支持步骤间取消；统一 `/api/tasks/{id}/cancel`；`task_queue` 注册表与启动中断恢复
- **导出**：按项目/搜索/域名/任务/索引状态筛选；导出前预览准确数量；超过 5000 条明确报错不静默截断；CSV 公式注入转义；响应头返回导出条数
- **网络与诊断**：`CRAWL_PROXY_URL` 代理（抓取器/单页/诊断/RSS）；抓取错误分层（dns/proxy/tls/timeout/http/robots/security/redirect/too_large/unsupported_type）；设置页一键网络诊断 + 首次配置引导清单
- **主题订阅（阶段 D 示例）**：「AI 产品更新」模板，多网页/RSS 来源、周期调度、内容变化检测、LLM 摘要 + 模板兜底、带来源引用报告、Markdown/JSON 导出；RSS/Atom 解析
- **工程**：请求 ID 结构化访问日志；`requirements.txt` 与 `pyproject.toml` 依赖统一；`.env.example` 补全新变量；前端移动端抽屉导航（触控 44px、Esc/键盘可达）
- **验收**：真实 MySQL 8 / Redis / DeepSeek / 本地 Embedding 全链路验收 **16/16 通过**（`docs/acceptance-record.json`）；中文 RAG 评测 Recall@1/3/5=1.0、来源覆盖 1.0、引用回答 4/4、无答案处理 1/1（`docs/eval-report.json`）；离线回归后端 120 项 + 前端 39 项

### 2026-12-20 — 任务中心与恢复（阶段 B-1：可靠任务）

- **统一任务视图**：新增 `GET /api/tasks`、`GET /api/tasks/{id}`，聚合 `agent_runs` 与 `crawl_tasks`（自主 Agent / 批量整站 / 单页），状态归一为 `running / queued / completed / partial / failed / cancelled / interrupted`
- **重启与刷新恢复**：任务创建时先落初始快照与完整配置（Agent 目标/种子/预算，批量 seeds/深度/页数/同域/指令）；数据库显示运行中但本进程无运行实例时显示为 `interrupted` 而不是永远"运行中"
- **任务详情页 `/tasks/:taskId`**：以服务端快照为准 → 分页回放事件 → 仍在运行时从最后 seq 续接 SSE（新增 `after` 查询参数），支持取消、复制配置、按原配置重试（新任务记录 `retry_of`；连续点击防重）
- **事件保留口径一致**：Agent 报告/发现/状态长期在 MySQL，事件默认保留 24 小时；事件过期后回放返回 `events_expired` 与保存的 `snapshot`（报告/发现/状态），前端历史回放恢复报告并提示"事件已过期"，不再停在运行中；批量/单页事件过期时展示数据库快照与统计
- **事件分页**：`/api/agent/{id}/events` 与 `/api/tasks/{id}/events` 支持 `after/limit`、`next_after/has_more/incomplete`，超长任务不会静默丢失后半段
- **测试**：后端 98 → 111 项，前端 25 → 36 项；未做数据库结构迁移

### 2026-11-22 — v4.1：安全加固 + 定时采集 + 可视化大屏 + 测试体系

- **安全**：SSRF 纵深防御补全（抓取总闸前移至 robots 之前；JS 渲染路径双层校验 + 重定向落地复查——修复 `use_js` 内网绕过）；Agent 种子 DNS 级校验 + 去重；Agent 预算原子落账（并行工具不再越预算）
- **新功能**：定时采集模块（周期任务 + 内容哈希变更检测 + 变更即情报）；参赛介绍首页（`/` 路由，控制台迁至 `/agent`）；监控可视化重做（知识库 Treemap / 渐变时间序列+告警阈值线 / Token 构成环形图 / 图谱按域名着色）；语义问答检索链路可视化；Agent 每步 token 曲线（压缩拐点可见）；**监控大屏模式**（暗色全屏+时钟+Esc）；采集活跃度热力图；知识库统计卡；数据导出（JSON/CSV）；Windows 安全启动入口 `run.py`
- **RAG**：BM25 懒重建（批量入库 N 篇从 N 次全量重建降为 1 次）；多轮问答上下文
- **测试与工程化**：74 项离线 pytest + `e2e_check.py` 全功能自检（29 项）+ GitHub Actions CI + 死代码清理
- **辅助模型（Ollama）完整保留**：上下文摘要/查询改写仍走本地模型，设置页模型分工区与顶栏主/辅双芯片照常展示

### 2026-10-25 — v4：视觉动效改版 + 采集问答闭环

- **修复采集→问答闭环**：批量爬取入库后补建 RAG 索引；Agent 抓取页面落库+索引（此前两者都进不了语义问答）
- **shadcn/ui**：Button（Radix Slot+CVA，兼容原 API）、Dialog（Radix a11y）、tw-animate-css
- **暗色高级感**：品牌光晕、玻璃拟态、发光 CTA、指令台聚焦描边
- **爬取动效**：指令台 + 全屏接管、顶部流光进度条、数字滚动、结果行 stagger 滑入；Agent 运行视图同款进度条
- **主题切换一致性修复**：切换时全站统一 250ms 颜色过渡（修复不同页面/元素快慢不一）

### 2026-10-25 — v3.1：模型角色可视化

- 侧边栏常驻模型状态卡（主力/辅助 + 在线状态）；Agent 时间线事件级模型徽章；问答模型链路行；导航三组分区；Agent 页两阶段布局；数据页 Dialog 三 Tab；设置页模型分工区

### 2026-10-25 — v3.0：Agent 内核 / 混合检索 / 前端现代化

- Agent 上下文滚动压缩、并行工具、Pydantic 工具注册表、领域记忆、双模型路由
- BM25+向量 RRF 混合检索、Ollama 查询改写、可选重排、流式问答、FAISS IDMap2
- React 19 / Vite 8 / Tailwind 4 / ECharts 6，首屏 bundle -84%，路由 lazy

### 更早

- 2026-10-15 移除 Docker 化本地直跑；2026-10-09 MongoDB→MySQL；2026-06 v2/v1 演进见 git 历史

---

## 许可与说明

本项目为学习/自用目的开发，DeepSeek/Ollama 调用请遵守对应服务条款，抓取请遵守目标站点 robots.txt 与当地法规。
