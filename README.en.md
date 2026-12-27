<p align="center">
  <img src="assets/minepack.png" width="96" alt="minepack icon" />
</p>

<h1 align="center">minepack</h1>

<p align="center">
  <strong>Minecraft Modpack Localization Workbench · Zero-Dependency Core · Web / Desktop / CLI / MCP</strong>
</p>

<p align="center">
  <a href="./README.md">中文</a> · <a href="./README.en.md"><b>English</b></a>
  &nbsp;|&nbsp;
  <a href="https://github.com/lishen2004328/minepack/releases">Releases</a>
  &nbsp;|&nbsp;
  <a href="https://github.com/lishen2004328/minepack/actions">Actions</a>
</p>

---

**minepack** translates tens of thousands of strings across a Minecraft modpack — mod language files, KubeJS overrides, FTB Quests, Patchouli books, and GuideME/AE2 guides — using LLMs or Microsoft Translator, and packages the results directly into ready-to-use resource packs and quest language files.

- **Zero third-party dependencies in the core engine**: runs on Python 3.9+ stdlib only (`http.server`, `urllib`, `zipfile`, `sqlite3`).
- **Four frontends sharing one service layer (`service.py`)**: Web UI, standalone Windows desktop app (`minepack.exe`), CLI, and a **14-tool MCP Server**.

---

## Live Demo

<p align="center">
  <img src="assets/demo.gif" width="880" alt="minepack feature demo" />
</p>

## Screenshots

| Workbench (Light) | Workbench (Dark) |
| :---: | :---: |
| <img src="assets/screenshots/workbench.png" width="440" alt="Workbench Light" /> | <img src="assets/screenshots/workbench-dark.png" width="440" alt="Workbench Dark" /> |
| **Safe Restore Preview (Snapshot Mode)** | **Project Management & Resume** |
| <img src="assets/screenshots/restore-modal.png" width="440" alt="Restore Preview Modal" /> | <img src="assets/screenshots/projects.png" width="440" alt="Projects" /> |
| **Jobs History & Modpack Filter** | **Smart Translation Review** |
| <img src="assets/screenshots/jobs.png" width="440" alt="Jobs" /> | <img src="assets/screenshots/review.png" width="440" alt="Review" /> |
| **Glossary** | **Providers & 15-Tool MCP** |
| <img src="assets/screenshots/glossary.png" width="440" alt="Glossary" /> | <img src="assets/screenshots/settings.png" width="440" alt="Settings" /> |

---

## Key Features

- **Modern Light / Dark Workbench UI**: Linear / Vercel-inspired desktop aesthetic, inline SVG icons, zero external CDNs, `tabular-nums` counters, light theme by default with persistent dark mode toggle.
- **Project Management & Resume**:
  - Tracks per-modpack progress, scan time, average QA score, job history, and last build report via a many-to-many `project_items` SQLite table so shared keys are reused across packs without distorting per-pack counts.
  - Stopping or exiting cancels queued batches immediately while persisting completed entries in SQLite; subsequent runs skip valid cached entries using `src_hash` fingerprinting.
  - Supports path re-linking when moving instances and **double-click job rows** to inspect detailed summaries, parameters, sample keys, errors, and QA failures.
- **Translation Scope Splitting & Routing**:
  - Scopes: `quests_title`, `quests_desc`, `mods_ui`, `mods_items`, `mods_other`, and `docs` (Patchouli / GuideME).
  - Preset filters, optional mod namespace filter (e.g., `mekanism,create`), per-scope default provider routing, and one-click upgrade from `edge` machine translations to LLM.
- **Broad Format Support & Titanium Shield Protection**:
  - Scans `mods/*.jar` (JSON and legacy `en_us.lang`, including nested `META-INF/jarjar/*.jar` and `META-INF/jars/*.jar` such as Sodium), `kubejs/assets/*/lang/en_us.json`, `kubejs/client_scripts/*.js`, and `en_us.json` inside `resourcepacks/*.zip`.
  - Supports FTB Quests legacy `en_us.snbt` (with component-level JSON rewriting) and 1.21+ `lang/en_us/*.json5`.
  - Supports Patchouli books, AE2 / GuideME Markdown guides (`ae2guide`, `guides`, `guideme_guides`), and **drag-and-drop single `.jar`/`.zip` translation**.
  - Protects `&`/`§` color codes, `%s` placeholders, `{image:...}` tags, Patchouli macros `$(...)`, `<item:...>`, and Markdown link URLs.
- **Smart Translation Review & Community Pack Import**:
  - Queue buckets: **Real Issues** / **Kept Original** / **Manually Reviewed** / **All Translations**, with live filtering by pack, source, FTB chapter, QA flag, provider, and keyword.
  - **Live Minecraft `&a`/`§6` color code preview**, batch confirm/retranslate, in-place save (`Ctrl+Enter`), and **history undo**.
  - JSON export/import and **community resource pack `.zip` import** (e.g., CFPA) tagged as `origin='community'`.
- **Multiple Providers & Target Languages**:
  - OpenAI-compatible (DeepSeek, Qwen, Kimi, Zhipu, Ollama, etc.), Anthropic, Azure Translator (Bing F0 free tier), **keyless Edge Translator** (with fallback IP support), and offline `mock`.
  - Target languages: `zh_cn`, `zh_tw`, `ja_jp`, `ko_kr`, plus built-in prompt presets (`default`, `tech`, `magic`, `rpg`, `concise`) and custom system prompts.
- **Ready-to-Play Output**:
  - Builds resource pack `.zip`, merges into `kubejs/assets`, writes quest translations (with `.bak` backups), and optionally enables the resource pack in `options.txt`.
  - Includes scan-time cost/ETA estimation and silent GitHub Release update checks.

---

## Quick Start

### Option 1: Desktop Executable (Recommended)
Download the latest `minepack.exe` from [GitHub Releases](https://github.com/lishen2004328/minepack/releases) and launch it directly on Windows x64 (no Python install required).

### Option 2: Run from Source (Web / Desktop)
```bat
:: Web UI (zero dependencies)
start.bat
:: or: python server.py 8770

:: Native desktop shell (optional deps)
pip install -r requirements-desktop.txt
start-desktop.bat
```

### Option 3: CLI
```bat
python cli.py scan      "D:\Minecraft\.minecraft\versions\FTB Evolution 2"
python cli.py translate "D:\Minecraft\.minecraft\versions\FTB Evolution 2" --scope quests --provider openai
python cli.py translate "D:\Minecraft\.minecraft\versions\FTB Evolution 2" --scope mods_items --provider edge --wait
python cli.py build     "D:\Minecraft\.minecraft\versions\FTB Evolution 2"
python cli.py stats
```

### Option 4: MCP Server (Claude Desktop / Cursor / Antigravity)
```json
{
  "mcpServers": {
    "minepack": {
      "command": "python",
      "args": ["<path>/minepack/mcp_server.py"]
    }
  }
}
```
Open **Model & Channels → MCP Integration** in the UI to copy the exact ready-to-use config for your machine. Exposes **14 tools**: `scan_pack`, `translate_pack`, `job_status`, `wait_job`, `stop_job`, `build_pack`, `list_projects`, `add_project`, `relocate_project`, `delete_project`, `get_stats`, `set_model`, `get_glossary`, `set_glossary`.

---

## Architecture

```text
Entry Layer (protocol translation only)
  server.py (HTTP+SSE) · cli.py (argparse) · mcp_server.py (stdio JSON-RPC) · desktop.py (pywebview+tray)
                                          │
Application Service Layer  service.py  ← single source of truth
  config / scan cache / projects / translation & routing / review & undo / community import / estimator / updates
                                          │
Domain Layer (core/, pure stdlib)
  db · store · scan · snbt · qjson5 · adapters · llm · validate · job · build
```

## Build & CI Release

```bat
pip install -r requirements-desktop.txt pyinstaller
python build_desktop.py
# Output: dist\minepack.exe
```

Pushing any `v*` tag triggers GitHub Actions on `windows-latest` to run syntax and MCP stdio checks, build `minepack.exe` with PyInstaller, and publish a GitHub Release automatically.

## Troubleshooting

- **Some mod UIs are still in English?**
  - Run a forced re-scan, translate the new items, rebuild the pack, and press `F3+T` in Minecraft to reload resources.
  - Note: Strings hardcoded directly in Java bytecode (rather than `lang` files) cannot be modified by static resource packs.
- **Cannot reach `edge.microsoft.com`?**
  - minepack includes a built-in fallback IP and also supports an optional HTTP proxy in Settings (e.g., `http://127.0.0.1:7890`).

## License

This project is licensed under the [MIT License](./LICENSE).
