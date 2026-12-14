# AGENTS.md

`siteflow-plugins`：SiteFlow 官方零构建声明式扩展插件包（`schema_version: 1`），仅包含 JSON 清单与原生 CSS/JS/SVG 静态资产。

## 校验命令

```bash
python3 scripts/validate_pack.py                # 优先委托兄弟仓库 SiteFlow 校验并核对契约一致
python3 scripts/validate_pack.py --standalone   # 离线按 schema/pack-contract.json 校验（与 CI 一致）
for f in plugins/*/assets/*.js; do node --check "$f"; done
```

## 结构与单一真相源

- `siteflow-pack.json`：顶层插件包清单，声明全部 `plugins/<id>`。
- `plugins/<id>/plugin.json` + `assets/`：单插件清单与静态资源（目录名必须与 `id` 一致）。
- `schema/pack-contract.json`：由 `SiteFlow` 导出的单一契约快照，禁止手工漂移修改；契约变更时在 SiteFlow 仓库运行：
  `uv run --frozen python -m app.extensions.pack_validator --export-contract ../siteflow-plugins/schema/pack-contract.json`
- `scripts/validate_pack.py`：本地与 CI 共用校验入口，自动优先委托 SiteFlow 实测并校验契约零漂移，离线回退读取 `schema/pack-contract.json`。

## 强约束

1. **零构建与零符号链接**：禁止引入打包链、CDN 或任何符号链接（包括 `CLAUDE.md` 必须保持普通文件 `@AGENTS.md`，否则 SiteFlow ZIP 解压安全校验会拒绝整包）。
2. **安全与 CSP 兼容**：禁止 `.innerHTML`、内联脚本与远程代码；使用 `document.createElement` / `document.createElementNS` / `.textContent` 与 `[data-sf-pack-plugin$=".<id>"]` 后缀选择器。
3. **SVG 与体积红线**：单资产文件 `<= 256 KB`；SVG 禁止 `<script>`、`<foreignObject>`、`on*=`、`style=`、`href=`、`javascript:` 及外部 `http(s)://`。
4. **插件解耦**：禁止在插件 CSS/JS 中耦合具体内置插件类名；角落悬浮元素统一使用 SiteFlow 通用偏移变量 `var(--sf-corner-{br,bl,tr,tl}-offset, 0px)`。
5. **适用性声明**：支持 `targets`（含 `blog`/`space`/`resume`/`bottle`）与 `requires`/`excludes` 能力位声明；修改或新增插件后同步更新 `README.md` 与 `README_CN.md`。
