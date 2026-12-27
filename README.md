<p align="center">
  <img src="assets/minepack.png" width="96" alt="minepack icon" />
</p>

<h1 align="center">minepack</h1>

<p align="center">
  <strong>Minecraft 整合包中文本地化工作台 · 零依赖核心 · Web / 桌面端 / CLI / MCP 四端同源</strong>
</p>

<p align="center">
  <a href="./README.md"><b>中文</b></a> · <a href="./README.en.md">English</a>
  &nbsp;|&nbsp;
  <a href="https://github.com/lishen2004328/minepack/releases">下载 Releases</a>
  &nbsp;|&nbsp;
  <a href="https://github.com/lishen2004328/minepack/actions">构建状态</a>
</p>

---

**minepack** 把 Minecraft 整合包里成千上万条英文文本（模组语言文件、KubeJS、FTB Quests 任务书、Patchouli 手册、GuideME/AE2 指南）交给 LLM 或微软翻译接口批量本地化，并直接产出可用的汉化资源包与任务书文件。

- **核心引擎零第三方依赖**：只需 Python 3.9+ 标准库（`http.server` + `urllib` + `zipfile` + `sqlite3`）。
- **四端共用同一套业务层（`service.py`）**：Web 界面、Windows 桌面端 exe（`pywebview` + 托盘）、CLI 命令行、以及 **14 工具 MCP Server**。

---

## 功能演示

<p align="center">
  <img src="assets/demo.gif" width="880" alt="minepack feature demo" />
</p>

## 界面截图

| 工作台（浅色） | 工作台（深色） |
| :---: | :---: |
| <img src="assets/screenshots/workbench.png" width="440" alt="工作台浅色" /> | <img src="assets/screenshots/workbench-dark.png" width="440" alt="工作台深色" /> |
| **安全还原预览（精准快照模式）** | **项目管理与中断续传** |
| <img src="assets/screenshots/restore-modal.png" width="440" alt="还原预览弹窗" /> | <img src="assets/screenshots/projects.png" width="440" alt="项目管理" /> |
| **任务记录与整合包分类筛选** | **译文复核与智能分桶** |
| <img src="assets/screenshots/jobs.png" width="440" alt="任务记录" /> | <img src="assets/screenshots/review.png" width="440" alt="译文复核" /> |
| **术语表管理** | **模型与通道 / 15 工具 MCP** |
| <img src="assets/screenshots/glossary.png" width="440" alt="术语表" /> | <img src="assets/screenshots/settings.png" width="440" alt="模型与通道" /> |

---

## 核心特性

- **全新浅色/深色工作台 UI**：Linear / Vercel 风格，纯内联 SVG 图标、无外部 CDN 依赖、等宽数字 `tabular-nums`、默认浅色主题可一键切换深色。
- **项目管理与中断续传**：
  - 每个整合包独立记录扫描时间、已译/总条数、质检均分、历史任务与构建产物（`project_items` 关联表保证跨包复用译文同时各自统计准确）。
  - 停止或进程退出时立即取消未启动批次，已完成进度实时落 SQLite，重跑自动跳过已译条目（按 `src_hash` 原文指纹校验）。
  - 支持目录重绑（迁移实例后保留历史关联）和双击任务行查看详情弹窗。
- **翻译范围拆分与分通道路由**：
  - 拆分为：`任务书 · 标题/章节`、`任务书 · 长描述`、`Mod · 界面/提示/配置`、`Mod · 物品/方块/实体`、`Mod · 书籍/命令/其他`、`手册与指南`。
  - 支持按范围预设一键勾选、按模组命名空间过滤（如 `mekanism,create`）、按范围绑定默认通道，以及一键「仅升级重翻 `edge` 直译条目」。
- **全面格式覆盖与 Titanium Shield 保护**：
  - 支持 `mods/*.jar`（含 `.json` 与旧式 `.lang`，并递归扫描 `META-INF/jarjar/*.jar` 与 `META-INF/jars/*.jar` 内嵌模组如 Sodium）、`kubejs/assets/*/lang/en_us.json`、`kubejs/client_scripts/*.js`、`resourcepacks/*.zip` 里的 `en_us.json`。
  - 支持 FTB Quests 旧版 `en_us.snbt`（组件级 JSON 改写）与 1.21+ 新版 `lang/en_us/*.json5`。
  - 支持 Patchouli 手册、AE2 / GuideME Markdown 指南（`ae2guide`、`guides`、`guideme_guides`），以及**拖放单个 `.jar`/`.zip` 直接汉化**。
  - 自动保护 `&`/`§` 颜色码、`%s` 占位符、`{image:...}`、Patchouli 宏 `$(...)`、`<item:...>` 与 Markdown 链接 URL。
- **智能译文复核与社区词库**：
  - 分桶筛选：**真实异常** / **保留原文** / **已人工校对** / **全部译文**；支持按整合包、来源、FTB 章节、告警、通道与关键词实时过滤。
  - **Minecraft `&a`/`§6` 彩色格式码实时预览**、批量确认保留、批量重翻、原位保存（`Ctrl+Enter`）、**修改历史一键撤销**。
  - 支持 JSON 词库导入导出，以及一键导入 **CFPA / 社区汉化资源包 `.zip`**（优先复用高质量人工译文）。
- **多通道与多语言**：
  - 支持 OpenAI 兼容（DeepSeek / 通义 / Kimi / 智谱 / Ollama…）、Anthropic、Azure 必应翻译（F0 免费 200 万字符/月）、**Edge 免密钥通道**（内置备用 IP 兜底）、离线 Mock。
  - 支持目标语言 `zh_cn` / `zh_tw` / `ja_jp` / `ko_kr` 与内置风格模板（标准 / 科技工业 / 魔法奇幻 / RPG 冒险 / 极简）。
- **产物与开箱即用**：
  - 一键生成资源包 `.zip`、合并写入 `kubejs/assets`、回填任务书（自动 `.bak` 备份），并可选自动写入 `options.txt` 启用资源包。
  - 扫描后自动估算费用与耗时；顶栏静默检查 GitHub Release 新版本。

---

## 快速开始

### 方式一：直接下载桌面端（推荐）
前往 [GitHub Releases](https://github.com/lishen2004328/minepack/releases) 下载最新 `minepack.exe` 双击即用（Windows 64 位，免安装 Python）。

### 方式二：源码运行 Web / 桌面版
```bat
:: Web 界面（零第三方依赖）
start.bat
:: 或：python server.py 8770

:: 桌面窗口版（需先装可选壳依赖）
pip install -r requirements-desktop.txt
start-desktop.bat
```

### 方式三：CLI 命令行
```bat
python cli.py scan      "D:\Minecraft\.minecraft\versions\FTB Evolution 2"
python cli.py translate "D:\Minecraft\.minecraft\versions\FTB Evolution 2" --scope quests --provider openai
python cli.py translate "D:\Minecraft\.minecraft\versions\FTB Evolution 2" --scope mods_items --provider edge --wait
python cli.py build     "D:\Minecraft\.minecraft\versions\FTB Evolution 2"
python cli.py stats
```

### 方式四：MCP Server（Claude Desktop / Cursor / Antigravity）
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
在界面「模型与通道 → MCP 服务接入」中可直接一键复制本机完整配置。共暴露 **14 个工具**：`scan_pack`、`translate_pack`、`job_status`、`wait_job`、`stop_job`、`build_pack`、`list_projects`、`add_project`、`relocate_project`、`delete_project`、`get_stats`、`set_model`、`get_glossary`、`set_glossary`。

---

## 架构

```text
入口层（只做协议转换，不含业务）
  server.py (HTTP+SSE) · cli.py (argparse) · mcp_server.py (stdio JSON-RPC) · desktop.py (pywebview+托盘)
                                          │
应用服务层  service.py  ← 唯一业务入口
  配置 / 扫描缓存 / 项目管理 / 翻译与范围路由 / 复核与撤销 / 社区包导入 / 费用估算 / 更新检查
                                          │
领域层（core/，纯标准库）
  db · store · scan · snbt · qjson5 · adapters · llm · validate · job · build
```

## 目录结构

```text
minepack/
├─ service.py              # 应用服务层
├─ server.py               # HTTP + SSE 服务
├─ cli.py                  # 命令行入口
├─ mcp_server.py           # MCP stdio 入口（UTF-8 自适应）
├─ desktop.py              # 原生窗口与系统托盘
├─ build_desktop.py        # PyInstaller 单文件打包脚本
├─ assets/minepack.png/ico # 应用图标
├─ core/                   # 零依赖领域核心
├─ web/                    # 单页工作台前端
├─ data/                   # config.json · glossary.json · translator.db（运行时忽略）
└─ .github/workflows/      # 推送 v* 标签自动构建 Windows Release
```

## 自行打包与自动发版

```bat
pip install -r requirements-desktop.txt pyinstaller
python build_desktop.py
# 产出：dist\minepack.exe
```

推送形如 `v1.5.2` 的 Git 标签时，GitHub Actions 会自动在 `windows-latest` 上执行语法检查、MCP stdio 自检、打包 `minepack.exe` 并发布到 Releases。

## 常见问题

- **极少数模组界面仍是英文？**
  - 先确认已执行「强制重新扫描」并重新构建，再进游戏按 `F3+T` 重载资源包。
  - 若某些模组采用嵌套 JAR-in-JAR（`META-INF/jarjar/`）或在 Java 代码中硬编码文本，请查看最新版本说明或反馈具体模组名。
- **无法直连 `edge.microsoft.com`？**
  - 内置备用 IP 自动兜底，也可在「模型与通道」里填写本地 HTTP 代理（如 `http://127.0.0.1:7890`）。

## License

本项目采用 [MIT License](./LICENSE) 开源协议。
