# minepack v1.4

<p align="left"><img src="assets/minepack.png" width="76" alt="minepack icon" /></p>

把 Minecraft 整合包里**几万条英文**（模组语言文件 + FTB Quests 任务书）交给任意 LLM 一键翻成中文，并直接产出可用的汉化资源包。

**零第三方依赖**：只要 Python 3.9+ 标准库（`http.server` + `urllib` + `zipfile` + `sqlite3`）。双击 `start.bat` 就能跑，不用 pip install、不用 Node、不用构建。

三个入口，同一套业务：

| 入口 | 适合谁 | 怎么起 |
|---|---|---|
| Web 界面 | 人 | `start.bat` → `http://127.0.0.1:8770` |
| CLI | 批处理 / CI | `python cli.py translate "路径" --wait` |
| MCP Server | Agent（Claude Desktop / Cursor） | 配置里加一条 `mcpServers` |

---

## 架构（v1.2）

```
入口层（只做协议转换，不含业务）
  server.py (HTTP+SSE)   cli.py (argparse)   mcp_server.py (JSON-RPC)
                              │
应用服务层  service.py  ← 唯一业务入口
  配置 / 扫描缓存 / 翻译 / 打包 / 统计 / 质检术语表
  core.job.JobManager：任务状态机 + 进度事件队列 + 状态落库
                              │
领域层（纯标准库，可单测，无 UI 依赖）
  snbt（解析重建）  scan（扫描）  llm（三通道）  validate（质检）
  store（译文仓库）  job（编排）  build（产物）  db（SQLite）
                              │
基础设施  sqlite3 · zipfile · urllib · 文件系统
```

**为什么这么分**：v1.0 里 `server.py` 和 `mcp_server.py` 各自实现了一遍读配置、扫描、起任务，改一处忘一处就会让两个入口行为分叉。现在业务只在 `service.py` 里写一次，入口层加起来不到 100 行有效逻辑。

---

## 快速开始

```bat
:: 双击 start.bat，或
python server.py 8770
```

1. 左栏填模型通道（DeepSeek / 通义 / Kimi / OpenAI / Anthropic / 本地 Ollama）→ **保存** → **测试连通**。
2. 右栏填整合包**实例根目录**（含 `mods\` 或 `config\ftbquests\`）→ **扫描**。
3. **开始翻译**。已译过的自动跳过，质检不过的自动单独重试一轮。
4. **生成汉化包**。默认装回实例，原文件留 `.bak`。

不花钱先验证流程：服务类型选 **离线 Mock**，`limit` 填 20 跑一遍。

### CLI

```bat
python cli.py scan      "D:\我的世界\.minecraft\versions\FTB Continuum 2"
python cli.py translate "D:\我的世界\.minecraft\versions\FTB Continuum 2" --limit 20 --provider mock
python cli.py translate "D:\我的世界\.minecraft\versions\FTB Continuum 2" --wait
python cli.py build     "D:\我的世界\.minecraft\versions\FTB Continuum 2" --no-install
python cli.py stats
python cli.py serve --port 8770
```

---

## 这一版改了什么（相对 v1.0）

| 项 | v1.0 | 现在 |
|---|---|---|
| 业务代码 | `server.py` / `mcp_server.py` 各一份 | 统一进 `service.py` |
| 译文存储 | 每包一个 `translations.jsonl` | SQLite `data/translator.db` |
| 查重 | `id` 存在即视为已译 | `id` + **原文指纹 `src_hash`**，原文变了自动作废 |
| 跨包复用 | 不能 | 同模组同键自动命中，少花钱 |
| 质检 | 无 | `core/validate.py`：占位符 / 格式码 / 段数 / 漏译 / 长度 / 术语 |
| 任务状态 | 只在内存，重启即丢 | 落 `jobs` 表，重启标 `interrupted`，可续跑 |
| 入口 | Web + MCP | Web + MCP + **CLI** |
| 术语表 | 无 | `data/glossary.json`，命中不到会标 `term:xxx` |
| SNBT 字符串 | 转义原样透传（模型看到 `\"The \"`） | **解码后交给模型**，回填再转义 |
| 内嵌 JSON 组件 | 整条跳过（223 条空洞） | **组件级改写**：只换 `text`/`extra` 字段，`color`/`hoverEvent`/`clickEvent` 一个字节不动 |
| 排版 | 整值重写，缩进会变 | 在原始 `raw` 内按下标局部替换，未译行逐字节不变 |
| 新增接口 | — | `/api/stats`、`/api/glossary` |

### v1.2：内嵌 JSON 组件怎么处理的

任务书里有 208 条形如
`["The ", {"text":"Fusion Reactor","color":"green"}, " fuses ", {"text":"deuterium","hoverEvent":{...}}]`
的条目。之前整条跳过，因为 SNBT 用 `\'` 转义单引号，这些元素根本不是合法 JSON。

现在的做法：

1. 解析时先做 **SNBT 反转义**（`\'` `\"` `\\` `\n`），还原成真实字符串；
2. 对能解析成文本组件的元素，**只抽出可翻译的文本字段**（`text`、`extra`、`children` 里的字符串），
   拍平成普通句子交给模型——不把 JSON 结构丢给模型，它就不会破坏结构；
3. 回填时按路径写回这些字段，其余键深拷贝保留，再紧凑 `json.dumps` + SNBT 转义；
4. 每个元素的下标记进 `Piece`，在原始 `raw` 里从后往前替换，换行缩进和元素分隔全部保真。

实测：208 条组件条目展开成 326 个组件片段，全量回填 2849 条后，
`zh_cn.snbt` 仍是 2861 条、括号 1945/1945 配平、7906 行不变、0 个 JSON 损坏。

### 数据规模（FTB Continuum 2）

| 指标 | v1.0 扫描 | 现在 |
|---|---|---|
| 待翻条目 | 28,281 | **28,493** |
| 待翻字符 | 1,001,889 | **1,091,772** |
| 任务书条目 | 2,637 | **2,849** |
| 被跳过的组件 | 223 | **0** |

### v1.3：新版 FTB Quests 任务书（1.21+，`lang/en_us/*.json5`）

1.21 之后的 FTB Quests 不再用单个 `config/ftbquests/quests/lang/en_us.snbt`，改成按语言分目录：

```
config/ftbquests/quests/lang/
├─ en_us/
│  ├─ chapter.json5 / chapter_group.json5 / file.json5 / image.json5 / reward_table.json5
│  └─ chapters/*.json5        （FTB Evolution 2 有 57 个文件、4,642 个键）
└─ zh_cn/                      ← 译文写到这里，键、文件名、目录层级与 en_us 完全镜像
```

- **值的两种形态**：单行字符串；或字符串数组（每个元素一段，`""` 是空行）。`core/qjson5.py` 用
  `flatten(value) → [str]` 与 `rebuild(value, trs)` 成对保持同序遍历，段落数一个不多一个不少。
- **内嵌 JSON 文本组件**：沿用 v1.2 的组件级改写，只替换 `text` 字段，其余结构原样。
- **整段结构标签**：`{@pagebreak}`、`{image:ftb:textures/... width:180 height:104 align:center}`、
  `{image\:\:...}` 这类不是给人读的文本。机器翻译会把里面的半角冒号改成全角「：」导致图片渲染不出来，
  所以 `MC_FMT_RE` 新增 `{...}` 分支，整段换成 `[[n]]` 保护起来；质检的 `STRUCTURAL_RE` 让它们直接放行，
  不再被判成 `untranslated` 而反复重试。
- **纯专名保留英文**：`EvilCraft`、`NauTec`、`Powah`、`FTB Skyline`、`&lNano Nook&r` 这类模组名/物品名，
  机器翻译会原样吐回。质检的 `is_kept_name()` 判定「≤4 个词且不含英文虚词」为专名，记 `kept_en` 警告放行
  （降 5 分），不再当漏译卡死。
- **`\&` 转义**：`Exploration \&\ Combat` 里的 `\&`、`\ ` 被 `MC_FMT_RE` 的 `\\[&§ ]` 分支保护，原样保留。
- **构建（`core/build.py`）**：先把译文写到 `output/<整合包>/quests_zh_cn/` 留档，再覆盖实例的
  `config/ftbquests/quests/lang/zh_cn/`（原有 `zh_cn` 先备份成 `zh_cn.bak`）。
- **构建时 mods 不能只看待译清单**：本工具上一轮装进 `resourcepacks/` 与 `kubejs/assets/` 的汉化包会把
  所有键标成「已覆盖」，`scan_pack(include_covered=True)` 专门给 build 用，把「仅被资源包/kubejs 覆盖」的键
  补回来（jar 自带的官方 `zh_cn` 不碰）。这类扫描不落库，统计口径不变。

实测（FTB Evolution 2）：任务书 57 个文件 / 4,568 条 / 739,554 字符 → 100% 译完；
`zh_cn/` 57 个文件与 `en_us/` 一一对应、键集合一致、0 处段数不符；mods 资源包 299 命名空间 / 71,368 键不变。

### SQLite 表

```sql
projects(root PK, name, created, last_scan)
items(id PK, project_root, source, ns, key, kind, src_hash, texts, file, updated)
translations(item_id PK, project_root, src_hash, texts, provider, model, ts, qa_score, qa_flags, origin)
jobs(id PK, kind, path, state, total, done, failed, chars_*, message, created, finished, result)
meta(key PK, value)
```

`items.id = sha1(source|ns|key)[:12]`，所以同一个模组的同一个语言键在不同整合包里是同一个 id——已经翻过的直接复用。`src_hash = sha1(原文)[:16]`，模组更新导致英文变化时，旧译文不会被当成有效译文。

### 质检规则（`core/validate.py`）

**fail（必须重翻，进游戏会坏）**
- 占位符/格式码集合不一致：`%s` `%1$s` `%.2f` `{name}` `&a` `§6` `\n` `[[...]]` `@p`
- 段落数与原文不一致
- 译文为空，或译文等于原文（漏译）

**直接放行**
- 整段结构标签（`{@pagebreak}` `{image:...}`）：`STRUCTURAL_RE` 命中即 `ok`，不参与漏译判定
- 原文没翻但像专名（≤4 个词且不含英文虚词，如 `Powah`、`&lNano Nook&r`、孤立片段 `A `）：记 `kept_en` 警告放行

**warn（能跑，但值得看一眼）**
- 长英文没有出现任何中文（`no_cjk`）
- 长度突变（中文通常比英文短，<18% 或 >6 倍会标）
- 术语表命中源文但译文没用到规定译名（`term:Mekanism`）

评分 `qa_score` 存在 `translations` 表里，`/api/stats` 能看到平均分和待复核条数。

---

## MCP 用法（让 Agent 自己干）

```json
{
  "mcpServers": {
    "minepack": {
      "command": "python",
      "args": ["<路径>/minepack/mcp_server.py"]
    }
  }
}
```

| 工具 | 作用 |
|---|---|
| `scan_pack` | 扫描 + 覆盖率 + 缓存已译比例 |
| `translate_pack` | 启动翻译（可临时覆盖模型配置），返回 job_id |
| `job_status` / `wait_job` | 查进度 / 阻塞等完成（带质检失败清单） |
| `build_pack` | 生成资源包 + kubejs + 任务书 |
| `get_stats` | 库统计、平均质检分、待复核数 |
| `set_model` | 设置通道并可选实测 |
| `set_glossary` | 设置术语表 |

Agent 标准流程：`set_model` → `scan_pack` → `translate_pack` → `wait_job` → `build_pack`。

> MCP 是 stdio 长连接：客户端断开时进程退出，后台翻译线程会跟着停（进度已入库，重连再跑会跳过已译部分）。想跑大任务，用 Web 或 CLI。

---

## HTTP API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 存活 + 数据库路径 |
| GET/POST | `/api/config` | 读/存配置（key 只回显首尾 4 位） |
| POST | `/api/test` | 用当前配置发一句测试 |
| POST | `/api/scan` | `{path, include_embedded_json, refresh}` |
| POST | `/api/translate` | `{path, limit, retranslate, config}` → job |
| GET | `/api/jobs` / `/api/job?id=` | 任务列表 / 单个任务（含历史） |
| GET | `/api/job/stream?id=` | SSE 进度流 |
| POST | `/api/job/stop` | 停止（已写入的译文保留） |
| POST | `/api/build` | `{path, out_dir, pack_name, install}` |
| GET | `/api/stats?path=` | 库统计 + 该包缓存覆盖率 |
| GET/POST | `/api/glossary` | 术语表读写 |
| GET | `/api/fs/list?path=` | 目录浏览 |

---

## 模型通道

四条通道：LLM（OpenAI 兼容 / Anthropic）、**Azure 必应翻译**（`bing`，免费额度）、**Edge 客户端翻译**（`edge`，完全免密钥）、离线 mock。

| 服务 | provider | base_url | model |
|---|---|---|---|
| DeepSeek | `openai` | `https://api.deepseek.com/v1` | `deepseek-chat` |
| 阿里通义 | `openai` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` |
| 月之暗面 | `openai` | `https://api.moonshot.cn/v1` | `moonshot-v1-32k` |
| 智谱 | `openai` | `https://open.bigmodel.cn/api/paas/v4` | `glm-4-plus` |
| OpenAI | `openai` | `https://api.openai.com/v1` | `gpt-4o-mini` |
| Anthropic | `anthropic` | `https://api.anthropic.com/v1` | `claude-sonnet-4-5` |
| 本地 Ollama | `openai` | `http://127.0.0.1:11434/v1` | `qwen2.5:14b` |
| Azure 必应翻译 | `bing` | `https://api.cognitive.microsofttranslator.com` | 不用填 |
| Edge 客户端翻译 | `edge` | 留空（自动用 translatetext） | 不用填 |

长任务（3000 字的任务描述）建议 32k 上下文，`batch_chars` 调到 3500~6000。100 万字符用 `deepseek-chat` 大约几十块量级。

### Azure 必应翻译（免费额度通道）

| 项 | 值 |
|---|---|
| provider | `bing` |
| base_url | `https://api.cognitive.microsofttranslator.com` |
| api_key | Azure Translator 订阅密钥 |
| region | 资源所在区域，如 `eastasia`、`global`（不填部分资源也能用，填了更稳） |
| 免费额度 | F0 层 **200 万字符/月**（这个整合包 109 万字符，约半个额度） |
| 计费超出 | 约 $10 / 100 万字符 |

这是必应翻译的官方接口（Bing Translator 的后继就是 Azure Translator），不是网页爬虫，稳定可用。申请路径：Azure 门户 → 创建「Translator」资源 → 定价层选 **F0（免费）** → 拿「密钥和终结点」页里的 Key 1 和 Region。

**它是直译通道，和 LLM 通道有三个关键差别：**

1. **不读 prompt**：没有系统提示词、没有术语约束，`temperature` / `model` 这些字段对它无效（UI 会自动清空模型名）。
2. **专名会翻错**：`Fluix Crystal` 会被直译成「流体水晶」。所以落库前会走一遍术语表后处理——`data/glossary.json` 里的词条按整词匹配替换成首选译名（先长词后短词，`Fluix Crystal` 不会被 `Fluix` 抢切）。要提升质量就往 `glossary.json` 里加词条。
3. **句子会生硬**：物品名/方块名这类短文本效果不错，任务书里的长剧情描述明显不如 LLM，会有翻译腔。

通道实现上会自动按 90 条 / 4500 字符切片（官方上限是 100 条、5 万字符），请求失败自动二分重试，结果与输入严格同序等长。

> 实测记录（2026-12）：`cn.bing.com/ttranslatev3` 网页接口一律返回 403（反爬已升级），无密钥爬取路不通；Google 免密钥端点 `translate.googleapis.com` 先 429 后超时，也不稳定。2026-12-24 复测：带假 key 请求 `api.cognitive.microsofttranslator.com` 返回 Azure 自己的 `401001 credentials missing or invalid`，说明**这条官方接口在本机网络下是通的，只差真 key**。

### Edge 客户端翻译（完全免密钥通道）

| 项 | 值 |
|---|---|
| provider | `edge` |
| base_url | 留空即可 |
| api_key | 不需要 |
| proxy | 视网络而定，见下 |
| 端点 | `POST https://edge.microsoft.com/translate/translatetext?from=en&to=zh-Hans&isEnterpriseClient=false` |
| 单次上限 | 约 5 万字符；本工具按 400 条 / 18000 字符切片（实测 500 条一批约 5 秒） |

这是 Edge 浏览器内置翻译用的端点，**没有任何鉴权**，body 直接是字符串数组 `["Hello world"]`，返回 `[{"translations":[{"text":"..."}]}]`。GitHub 上现在还在维护的免 key 项目（`bing-translate-api` v4.3+、`microsoft-translate-api`、`@lmk123/free-microsoft-translator`）走的都是它。

**关键前提：微软在 2026 年 8 月下线了老教程里的 `edge.microsoft.com/translate/auth`（现在固定 404），免密钥路径换成了这个新端点。** 所以以前能用、现在不能用的老代码，基本都是还在追 auth 那套。

这条通道的唯一门槛是**网络能不能到 `edge.microsoft.com`**：

- 本机（福州联通住宅宽带）2026-12-24 实测：`edge.microsoft.com` 解析到 `150.171.27.11` / `150.171.28.11`，TCP 443 **两个都超时**；无 IPv6 记录，本机也无 IPv6 出口 → 按 DNS 结果直连完全不可达（`WinError 10060`）。
- 对照：`api-edge.cognitive.microsofttranslator.com`、`api.cognitive.microsofttranslator.com` 都通（0.1~0.4s）。所以不是"微软整体被墙"，是 DNS 返回的那两个 IP 在你的线路上不通。
- **已在代码里内置兜底**：`EDGE_FALLBACK_IPS = ('13.107.42.16',)`。走 DNS 的连接超时后，自动改成「TCP 直连该 IP + TLS 用 `edge.microsoft.com` 做 SNI」，证书 SAN 校验通过、返回 200，**不用挂代理**。进程内一旦确认 DNS 那条路不通，后续请求直接走 IP，不再每次白等 8 秒。
- 于是同一台机器上不需要代理，`service.test_llm({'provider':'edge'})` 就能返回 `{"ok": true, "reply": "可用"}`。
- 想手工换出口：`--edge-ip 13.107.42.16`（或 `LLMConfig.edge_ip`）。走代理也可以，在 UI 的「代理」框填 `http://127.0.0.1:7890`（Clash 默认），或写进 `data/config.json` 的 `proxy` 字段。代理地址填了但端口没人监听时会立刻报 `WinError 10061 目标计算机积极拒绝`，一眼能看出来是代理没开。
- 限流：短时间连续请求会被服务端 RST（`WinError 10054`），单批调小、失败退避（或 `--concurrency 1`）就能继续，几十秒后自行恢复。

自测命令：

```powershell
# 直连（会自动用备用 IP 兜底）
python -c "import json,service;print(json.dumps(service.test_llm({'provider':'edge'}),ensure_ascii=False))"
# 走本地代理（先在 Clash 里开好）
python -c "import json,service;print(json.dumps(service.test_llm({'provider':'edge','proxy':'http://127.0.0.1:7890'}),ensure_ascii=False))"
```

返回 `{"ok": true, "reply": "可用"}` 就说明通了。它是直译通道，和 `bing` 一样会走术语表后处理（`core/job.py` 的 `_fix_terms` 对 `bing` / `edge` 都生效）。

**格式码保护（`MC_FMT_RE`）**：Minecraft 的 `&1`/`&o`/`§r`、`%s`/`%1$s`/`%,d`、字面 `\n` 以及真换行，发请求前统一换成 `[[n]]` 占位符，翻完再按原序号还原，避免机器翻译把它们吞掉或重排。长文本里占位符偶发仍被吞时，会自动退回「按码切碎、只翻文字片段再拼回」的兜底路径（`_translate_split`），保证一个码都不丢。

**质检兜底（`origin='kept'`）**：` %s`、`  - %s`、`floorDiv`、`min` 这类本来就没有可译内容的条目，质检会判 `untranslated`。逻辑是「先重试一次，仍然与原文相同就按**原文**原样落库并标记 `origin='kept'`」——既不会放过真漏翻，也不会无限重试卡死。统计里 `flagged` 就是这些被保留的条目数，日后可单独复查。

`proxy` 字段是全局的，`bing` 通道也会用它——如果你人不在国内或 Azure 资源在海外区，同样可以靠它加速。

---

## 目录结构

```
minepack/
├─ service.py             # 应用服务层：唯一业务入口
├─ server.py              # Web 入口（HTTP + SSE）
├─ cli.py                 # 命令行入口
├─ desktop.py             # 桌面版入口（原生窗口 + 托盘 + 通知，可选）
├─ mcp_server.py          # MCP stdio 入口
├─ start.bat              # 只起 Web 服务，用浏览器打开
├─ start-desktop.bat      # 桌面窗口版（关窗缩托盘）
├─ start-tray.bat         # 静默托盘版（不弹窗、不抢前台）
├─ requirements-desktop.txt
├─ config.example.json
├─ core/
│  ├─ db.py               # SQLite schema + 连接
│  ├─ store.py            # 译文仓库（指纹校验 + 旧 JSONL 迁移）
│  ├─ snbt.py             # SNBT 字符级解析 / 重建
│  ├─ qjson5.py           # 新版 FTB Quests 任务书 lang/**.json5 扫描 / 回填
│  ├─ scan.py             # 整合包扫描
│  ├─ llm.py              # LLM 通道 + 切批 + 二分重试 + JSON 提取
│  ├─ validate.py         # 质检 + 术语表
│  ├─ job.py              # 状态机 + 进度事件 + 落库
│  └─ build.py            # 资源包 / kubejs / 任务书
├─ web/index.html         # 单页界面（内联 CSS/JS）
├─ data/                  # config.json · glossary.json · translator.db
└─ output/                # 生成的汉化包与 report.json
```

---

## 桌面版（v1.3）

```bat
pip install -r requirements-desktop.txt -i https://mirrors.huaweicloud.com/repository/pypi/simple/
python desktop.py            :: 原生窗口，关窗缩到托盘
python desktop.py --hidden   :: 静默启动：不弹窗、不抢前台，只驻留托盘
python desktop.py --browser  :: 没有 pywebview 时强制用 Edge/Chrome 的 --app 窗口
python desktop.py --no-tray  :: 不要托盘，关窗即退出
```

- **壳是壳，引擎是引擎**：桌面版只是给同一个 `index.html` 套一层原生窗口，`core/` `service.py` 仍然零第三方依赖。
- **单实例**：启动先探测 8770 端口，已有后端就复用，不会开第二个服务抢同一个 SQLite。
- **任务通知**：托盘每 3 秒轮询任务，从 `running` 变成 `done`/`error`/`stopped` 时弹 Windows 气泡，翻译跑完不用盯着窗口。
- **关窗行为**：默认缩到托盘（不是退出），托盘菜单有「打开界面 / 停止当前任务 / 打开输出目录 / 退出」。

### 高分屏的一个坑（已解决）

pywebview 在 Windows 上建窗用的是物理像素，但 WebView2 报的 `innerWidth` 取决于进程的 DPI 感知状态。实测 3840×2160 @175%：

| 进程 DPI 声明 | 窗口物理宽 | WebView2 视口 | 结果 |
|---|---|---|---|
| 先声明 Per-Monitor aware | 2208 | `innerWidth=2197`, dpr 1.75 | 页面被放大 1.75 倍，右栏被切掉一半 |
| 不声明（默认） | 2226 | `innerWidth=1187`, dpr 1.75 | 布局正确，两栏完整 |

所以 `desktop.py` **默认不声明 DPI 感知**，让系统统一缩放；需要时用环境变量 `TRANSLATOR_DPI_AWARE=1` 打开。窗口尺寸也不是硬编码，而是建窗后再按工作区比例（宽 58%、高 78%）`resize` 一次——直接建大窗会被系统 clamp 到一个奇怪尺寸。

---

## 升级与回退

- **旧数据自动迁移**：启动时会找 `data/packs/<路径哈希>/translations.jsonl`，导入后重命名为 `*.jsonl.imported`（不删）。
- **回退到 v1.0**：重构前的完整代码在项目上级目录 `_backup_v1_before_sqlite/`，拷回来即可；删掉 `data/translator.db` 不影响原始整合包。
- **想重新统计**：直接删 `data/translator.db*`，下次扫描会重建 items（约 2 秒），代价只是丢了译文缓存（旧 JSONL 已改名，删库后不会再自动导入）。

---

## 已知边界

- **内嵌 JSON 组件**：已默认纳入并做组件级改写。左侧开关关掉即回到"跳过组件条目"的保守模式（跳过的条数会在扫描结果里显示）。
- **纯 `{"translate": "..."}` 引用组件**：这类没有可译文本，仍然原样保留（由游戏按语言键去翻译，属正常行为）。
- **只翻 en_us → zh_cn**。
- **不自动下载社区汉化包**。把 CFPA 等 zip 丢进 `resourcepacks/`，扫描器会把里面的 zh_cn 计入"已覆盖"，只翻剩下的。
- **资源包生效**：zip 已复制到 `resourcepacks/`，要在游戏"资源包"界面启用一次（或写进 `options.txt` 的 `resourcePacks`）。任务书是文件级生效：旧版写 `zh_cn.snbt`，1.21+ 新版写 `lang/zh_cn/` 目录（与 `lang/en_us/` 镜像）。
- **不碰原始文件**：`zh_cn.snbt` / `lang/zh_cn` 覆盖前留 `.bak`（`zh_cn.bak`）；`kubejs/assets` 走合并写入；资源包是新文件。

## 下一步

1. **更多格式适配器深化**：支持 JAR 内置 Patchouli 手册 / GuideME 指南与 KubeJS 脚本字符串提取。
2. **自定义提示词模板编辑器**：按整合包类型（科技/魔法/RPG）管理 system prompt 与术语包。
3. **版本更新与自动检查**：启动时可选检查 GitHub Release 新版本。
