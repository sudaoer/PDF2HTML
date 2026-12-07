# PDF2HTML

PDF2HTML 是一个由 Codex 运行的本地工作流，用于把 Zotero 中的论文转换为离线双语阅读页面。阅读器面向电脑和平板横屏，正式支持 `1024 CSS px` 及以上的视口宽度。Zotero 提供只读来源，MinerU 在本地解析 PDF，当前活跃的 Codex 会话将英文译成简体中文。

## 环境准备

```powershell
pixi install
pixi run install-browser
```

Pixi 锁定 Python 3.12 和 MinerU 4.3.0。默认环境使用 NVIDIA GPU，也可用 `pixi install -e cpu`
安装独立 CPU 环境。仓库包含可直接运行的 Vue 构建产物。修改前端时用
`pnpm install --frozen-lockfile` 安装依赖，再用 `pnpm build` 刷新构建产物。

### 准备 MinerU 权重

权重默认位于用户目录下的 `~/.mineru/models`。自定义位置时，用 `PDF2HTML_MINERU_MODEL_DIR`
指定 PDF2HTML 的权重目录，为 MinerU 的准备命令将 `MINERU_MODEL_BASE_DIR` 设为同一目录。
可用 `uv tool install modelscope-hub` 安装 ModelScope CLI。先用 `modelscope download` 下载到
模型目录中的仓库短名子目录，再由 `mineru-kit models download` 补齐并登记文件，最后执行
`mineru-kit models verify`。

| 环境 | 小模型后端 | 视觉语言模型引擎 | ModelScope 仓库 |
| --- | --- | --- | --- |
| WSL 或 Linux CUDA | `torch` | `vllm` | `OpenDataLab/MinerU-4_models_torch`、`OpenDataLab/MinerU2.5-Pro-2605-1.2B` |
| Windows 原生 CUDA | `torch` | `lmdeploy` | `OpenDataLab/MinerU-4_models_torch`、`OpenDataLab/MinerU2.5-Pro-2605-1.2B` |
| CPU | `onnx` | `llama-cpp` | `OpenDataLab/MinerU-4_models_onnx`、`jinzhenj/MinerU2.5-Pro-2605-1.2B-GGUF` |

WSL 的 `standard` 使用 Torch 小模型和 vLLM。权重下载和预检使用同一个模型目录。

```bash
export MINERU_MODEL_BASE_DIR="${PDF2HTML_MINERU_MODEL_DIR:-$HOME/.mineru/models}"
modelscope download OpenDataLab/MinerU-4_models_torch --local-dir "$MINERU_MODEL_BASE_DIR/MinerU-4_models_torch"
modelscope download OpenDataLab/MinerU2.5-Pro-2605-1.2B --local-dir "$MINERU_MODEL_BASE_DIR/MinerU2.5-Pro-2605-1.2B"
pixi run mineru-kit models download --tier standard --small-backend torch --vlm-engine vllm --source modelscope
pixi run mineru-kit models verify --tier standard --small-backend torch --vlm-engine vllm
pixi run pdf2html preflight --tier standard
```

WSL 默认使用 CUDA 13.0、Torch 2.11 和 vLLM 0.21。Windows 使用 cu128 和 LMDeploy 0.18，
按表选择对应引擎，PowerShell 中用 `$env:MINERU_MODEL_BASE_DIR` 读取或设置模型目录。
CPU 环境的权重命令和预检均使用 `pixi run -e cpu`。`basic` 和 `flash` 使用小模型，准备时
选择 `--tier basic`，只下载对应的小模型仓库。`advanced` 共用 `standard` 的权重。

### 在 WSL 中运行

Windows 运行 Zotero，WSL 运行本仓库的 Pixi、MinerU 和阅读服务。此方式要求 WSL
使用镜像网络模式，并将 Windows 本地盘符按默认规则挂载到 `/mnt/<小写盘符>`。
在 WSL 终端执行上面的安装和预检命令；Zotero 需在 Windows 中运行并启用本地 API。
镜像网络下仍使用 `http://localhost:23119/api`，无需配置 Windows 主机 IP。
Zotero 返回的 `file:///C:/...` 附件地址会映射为 `/mnt/c/...`；附件所在盘必须已挂载，
且 WSL 用户能够读取该 PDF。MinerU 使用 WSL 中的 NVIDIA GPU，预检会检查 CUDA。
从 Windows 浏览器访问 WSL 中启动的阅读服务时，使用
`http://127.0.0.1:8765/`。

## 科研知识库位置

PDF2HTML 保存工具代码和 `.work/` 中的解析、布局及翻译工作状态。论文 bundle、科研笔记和
知识条目保存在外部独立的 Git 科研知识库。两个仓库分别提交，不使用子模块或目录联接。

在工具仓库根目录创建不受 Git 跟踪的 `pdf2html.local.toml`：

```toml
knowledge_root = '../../Research/knowledge'
```

相对路径以工具仓库当前工作目录为基准，也可使用绝对路径，例如
`knowledge_root = 'C:/Users/hhj/Documents/Research/knowledge'`。配置优先级为
`PDF2HTML_KNOWLEDGE_ROOT` 环境变量、`pdf2html.local.toml`、旧的 `output/` 默认目录。
配置错误会报错；配置文件缺失且未设置环境变量时才使用旧默认值。新机器上应先恢复路径
配置，再执行构建或启动阅读器。

在 WSL 中，`knowledge_root` 必须写成 WSL 可访问的 Linux 路径，例如
`'/home/<user>/Research/knowledge'`。若科研知识库保存在 Windows 的 `C:` 盘，
则使用 `'/mnt/c/Users/<user>/Documents/Research/knowledge'`。

`publish` 和默认的 `serve` 使用 `<knowledge-root>/library`。`build`、`verify` 和
`serve --job <job-id>` 在当前任务目录内构建、校验和预览候选归档。科研知识库内部保留
`library/papers/`、`notes/`、`knowledge/`、`projects/`、`inbox/` 和 `templates/`，因此
论文与知识条目的相对链接不依赖 PDF2HTML 工具目录的位置。阅读器只暴露论文库，人工
笔记仍通过 Markdown 编辑器阅读。

迁移已有科研知识库时，应整体保留 `.git` 和内部目录，先记录文件哈希，再核对迁移后的
内容。复制完成后更新 `knowledge_root` 或 `PDF2HTML_KNOWLEDGE_ROOT`。已有归档沿用原路径、
Markdown、`paper.json` 和媒体格式。保留旧 `.work/jobs/` 中的 PDF 与译文，供原件定位和译文
复用。重跑论文时用 `prepare` 创建新版任务，在新版块上重新审阅和校订。

## Zotero 连接

`preflight` 检查 Zotero API 版本 3、Poppler、MinerU 的档位、引擎、设备及权重。GPU 环境会
检查 CUDA。Zotero 必须处于运行状态，并启用 **设置（Settings）> 高级（Advanced）> 允许此计算机上的其他应用程序与 Zotero 通信（Allow other applications on this computer to communicate with Zotero）**。

## 论文工作流

每次只准备一个条目选择器（item selector）：

```powershell
pixi run pdf2html prepare --item "Exact Zotero title"
pixi run pdf2html prepare --item CI7QK99V
```

小批量任务也可以改用精确的合集（collection）或标签（tag）：

```powershell
pixi run pdf2html prepare --collection "Reading Queue"
pixi run pdf2html prepare --tag pdf2html
```

`prepare --tier` 支持 `flash`、`basic`、`standard`、`advanced`，默认 `standard`。例如，可用
`pixi run -e cpu pdf2html prepare --item CI7QK99V --tier basic` 在 CPU 环境处理论文。
批量选择器逐篇处理。再次运行时会按 PDF、MinerU 版本、档位、运行配置和权重复用已校验的
解析结果。`--force-parse` 强制重跑，失败时保留上次成功结果。

`prepare` 将 PDF 复制到 `.work/jobs/<job-id>/source.pdf`，由本地 MinerU 解析全部页面，
保存 Middle JSON、Content List V2 和媒体。命令报告源语言布局预览和 `layout_report.json`
的路径。对照源 PDF、MinerU 块和 `1024`、`1440 CSS px` 的预览完成版面审查后，再锁定布局
并开始翻译。组合图、页注等可从带哈希前置条件的校订文件修正。

论文元数据标题是唯一的 `h1`，正文主节从 `h2` 开始。`layout_report.json` 的
`heading_outline` 给出原始层级、最终层级、对齐方式和判定依据。解析块提供层级和位置，
可唯一匹配的 PDF 文本行可辅助标题拆分，证据不足的情况交由人工复核。

数学伪代码使用独立的 `algorithm` 块：保留原有行序、缩进和行号，逐行渲染公式，
自然语言进入翻译任务。MinerU 标为普通代码的算法，须对照源 PDF 后通过
`reclassify` 改为 `algorithm`。阅读器提供中英文算法文本，Markdown 导出保留公式和
步骤结构；真正的 `code` 块继续按原文代码显示。
算法被拆成多个文本或公式块时，可用 `group` 并指定 `kind: "algorithm"` 合并同页
目标。该操作核对每个原块的指纹，按文档顺序保留首块 ID，并记录原块 ID、页码与
bbox；不接受图分组的图注、标签和裁图参数。合并后的正文仍通过独立文本校正核对。

将 `layout_overrides.json` 放在 `.work/jobs/<job-id>/` 下，修改后用 `layout` 重新生成预览。

```powershell
pixi run pdf2html layout --job <job-id>
```

`layout_report.json` 的 `override_targets` 为每个可操作块给出 `id`、`page`、`bbox` 和 `block_hash`。override 必须逐字复制这些前置条件，并同时绑定 PDF 与 MinerU 内容哈希：

```json
{
  "schema_version": 1,
  "job_id": "<job-id>",
  "source_sha256": "<manifest source.sha256>",
  "content_sha256": "<layout_report normalization.content_sha256>",
  "operations": [
    {
      "op": "group",
      "targets": [
        {"id": "<block-a>", "page": 0, "bbox": [0, 0, 0, 0], "block_hash": "<hash-a>"},
        {"id": "<block-b>", "page": 0, "bbox": [0, 0, 0, 0], "block_hash": "<hash-b>"}
      ],
      "caption_from": "<block-id>",
      "layout": "auto",
      "reason": "已对照源 PDF 核对"
    }
  ]
}
```

若子图标签已嵌入图片、未出现在 MinerU 图注中，人工核对 PDF 后可为 `group` 添加 `"labels": {"<block-a>": "(a)", "<block-b>": "(b)"}`。映射必须覆盖全部且仅包含分组目标，标签按几何阅读顺序从 `(a)` 连续排列，并与已有图注标签一致；`caption_from` 仍指定总图注来源，不修改源图注。

`move` 使用两个 target（移动块、锚点）以及 `before_id` 或 `after_id`；`reclassify` 使用一个 target 和受支持的 `kind`，改为 `heading` 时还必须提供 1–6 的 `level`；`drop` 使用一个 target 和必填原因。override 不能修改文本、图片路径、译文或 HTML，任何前置条件失配都会使整份文件失效。标题层级属于块指纹的一部分，因此刷新归一化规则后必须从最新报告复制 target。

当同一张图被拆成多个资产，而真实子图标签并不对应这些资产时，可在 `group` 中增加
`"source_crop": [90, 85, 910, 545]`。如果单个图块的资产裁掉了图内列标题或标签，也可使用
带 `source_crop` 的 `group` 修复：`targets` 只包含该图块，`caption_from` 指向同一图块，
裁剪范围包含该块的完整 bbox 及源 PDF 中缺失的图内内容。普通 `group` 仍须至少两个目标。
四个数为源 PDF 页面的归一化坐标
`[x0, y0, x1, y1]`，左上角为原点，各轴范围为 `0..1000`。必须对照源 PDF 确认裁剪范围
保留完整图内标签且不纳入总图注；范围必须有效、有限，并包含所有 target 的 bbox。
所有 target 仍须为同页图块，逐字保留当前报告中的页码、bbox 和块指纹，`caption_from`
必须指向其中具有完整图注的块。`source_crop` 不能与 `labels` 混用，也不能用于其他操作。

此分组会生成一个普通 `figure`。工具只读取作业中的 `source.pdf`，核对 SHA-256 后使用
`pdftoppm` 以 150 DPI 渲染该页并裁剪，保留源图真实标签。派生 PNG 使用内容哈希命名，写入
content list 同目录下独立的 `pdf2html-crops/`，不覆盖 MinerU 文件。图块记录源哈希、裁剪范围、
原始块和图注来源。`text_corrections.json` 仍使用原 `caption_from` 块的前置条件校正总图注。
CLI 的 `build` 和 `verify` 会对照已审阅文档与源 PDF 重现裁图；缺失媒体可以重建，已有媒体
内容失配则失败。离线 bundle 核验继续只依赖 bundle 本身。

源 PDF 证实 MinerU 文本识别有误时，在作业目录创建 `text_corrections.json`，逐项校正块的
`source`、`caption_source` 或已有的 `footnote_source`。它与结构性 override 分开管理。
每项使用最新 `layout_report.json` 中的 `override_targets` 作为目标，并填写核对原因。

```json
{
  "schema_version": 1,
  "job_id": "<job-id>",
  "source_sha256": "<manifest source.sha256>",
  "content_sha256": "<layout_report normalization.content_sha256>",
  "corrections": [
    {
      "target": {"id": "<block-id>", "page": 0, "bbox": [0, 0, 0, 0], "block_hash": "<hash>"},
      "field": "source",
      "value": "<checked text>",
      "reason": "已对照源 PDF 第 1 页核对"
    }
  ]
}
```

人工分组或裁图的题注和注释，以分组前 `caption_from` 块的前置条件绑定
`caption_source` 和 `footnote_source`。若源 PDF 证实 OCR 误将图内文字抽成一条注释，
可将 `footnote_source` 校正的 `value` 设为空字符串以移除此条注释。
修改后重新运行 `layout`、视觉审查和 `finalize-layout`。源文字变更会使对应译文失效，
须补全新的翻译任务，再运行 `build` 与 `verify`。不得直接编辑 MinerU 输出或生成的论文 bundle。

预览通过后锁定结构并生成翻译任务：

```powershell
pixi run pdf2html finalize-layout --job <job-id>
```

`finalize-layout` 会从同一 Zotero 条目、同一 PDF SHA-256 的已验证归档或旧任务翻译文件
读取译文。仅当片段角色、原文、原文哈希、受保护标记及其出现次数匹配，且有效译文唯一时
才预填。复用报告记录复用、冲突和待译数量。查看命令给出的 `translation_tasks` 和
`translations` 路径，填写剩余的 `target: null`，保留片段 ID、源文本、源哈希、公式、URL、
DOI 字符串和引文标记。

`build` 在任务目录中生成 `paper.en.md`、`paper.zh-CN.md`、自包含的 `paper.json` 和
内容寻址的 `media/`。用 `verify` 校验候选归档，并在现有阅读器中预览。

```powershell
pixi run pdf2html build --job <job-id>
pixi run pdf2html verify --job <job-id>
pixi run pdf2html serve --job <job-id> --host 127.0.0.1
```

完成确定性校验和视觉核验后，用 `publish` 发布归档，再用 `status` 查看任务状态。

```powershell
pixi run pdf2html publish --job <job-id>
pixi run pdf2html status --job <job-id>
```

`publish` 将首次发布的候选归档写入 `<knowledge-root>/library/papers/<paper-id>/`，在
`library/shelf/<paper-id>.json` 记录 UTC 入库时间 `added_at`。历史 `git_archive` 记录
使用首次 Git 归档时间作为入库时间的近似值。已有正式归档时，命令先报告
旧、新修订号以及消失的锚点和同名锚点的内容差异。检查引用和批注后，用
`pixi run pdf2html publish --job <job-id> --replace-revision <旧修订号>` 显式替换。替换保留
原入库时间和可恢复的旧归档备份。

启动只读本地书架：

```powershell
pixi run pdf2html serve --port 8765
```

在当前环境生成视觉检查用 PNG（PDF 页码从 1 开始）：

```bash
pixi run pdf2html render-pdf --pdf .work/jobs/<job-id>/source.pdf --page 6 --dpi 150 --output /tmp/source-p6.png
pixi run pdf2html render-web --url file:///absolute/path/to/layout_preview/index.html --output /tmp/layout.png --width 1440 --selector '#<block-id>'
pixi run pdf2html render-web --url http://127.0.0.1:8765/papers/<paper-id>/ --output /tmp/reader.png --width 1024 --wait-for .paper-body --selector '#<block-id>'
```

`render-web` 使用当前系统的 Playwright 无头 Chromium。首次使用时运行 `pixi run install-browser` 下载对应系统的浏览器；WSL 内会使用 Linux 浏览器。`--selector` 只截取指定页面元素；省略它时截取视口，加入 `--full-page` 时截取整页。`--height` 设置视口高度。

服务默认监听 `0.0.0.0`，本机打开 `http://127.0.0.1:8765/`，内网设备使用
`http://<本机内网 IP>:8765/`。需要限定地址时使用 `--host`，例如
`pixi run pdf2html serve --host 127.0.0.1 --port 8765`。书架支持按入库时间、发表日期
及标题排序，默认最近入库在前；时间缺失项排在末尾。搜索过滤后的论文卡片使用同一
排序方式，搜索命中条目按相关性排列。服务只读取论文和书架元数据，提供 Vue
书架、双语阅读器和中英文全文搜索。Markdown、sidecar 和媒体也可通过每篇论文的
`/papers/<paper-id>/` 路由读取；服务只允许 `paper.json` 与 Vite manifest 中列出的
文件，不提供任意文件系统访问。

## 质量检查

```powershell
pixi run lint
pixi run typecheck
pixi run test
pnpm lint
pnpm typecheck
pnpm test
pnpm build
```

确定性校验会直接检查 bundle schema、canonical revision、Document/译文重建、
Markdown AST、受保护 token、公式、块/段落标记、图形组、媒体哈希和路径安全，
并通过应用内 HTTP 请求验证 shelf、Markdown、JSON、media、assets、全文搜索与
ETag/304。任何失效的 override 都会阻止布局锁定。此外，Codex 会将源 PDF 页面与
Vue 阅读器进行对比，并在交付前分别以桌面宽度和 `1024 CSS px` 平板横屏宽度检查站点。

## 许可

本项目采用 [MIT 许可](LICENSE)。随前端分发的第三方代码和字体保留各自许可，
详见 [第三方许可声明](THIRD_PARTY_NOTICES.md)。论文原文、译文和图片等用户处理的
内容不属于本项目的 MIT 授权范围。
