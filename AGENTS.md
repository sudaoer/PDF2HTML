# PDF2HTML Codex 工作流

本仓库由 Codex 代用户维护。完整的论文处理任务包括 Zotero PDF 解析、翻译、构建、
核验及归档发布。

## 仓库职责与语言

- 根仓库是 PDF2HTML 工具仓库，保存源代码、测试、前端资源和工作流文档。
- 科研知识库位于工具仓库之外，是独立的 Git 仓库，保存已验证的论文 bundle、科研笔记
  和知识条目。通过 `pdf2html.local.toml` 的 `knowledge_root` 配置位置；环境变量
  `PDF2HTML_KNOWLEDGE_ROOT` 优先。Windows 配置使用 Windows 路径；WSL 配置须使用
  WSL 可访问的 Linux 路径。本机 Windows 位置为
  `C:/Users/hhj/Documents/Research/knowledge`。
- 下文 `<knowledge-root>` 指配置解析后的科研知识库根目录。`output/` 仅作为未配置时的
  旧路径兼容，继续保持忽略；不要建立子模块、目录联接或复制一份日常使用的知识库。
- 说明文档、人工笔记、知识条目和提交信息使用简体中文。
- 命令、路径、代码标识符、公式、DOI、URL、英文原文、引用标记和受保护术语保持原样。

## 安全与来源规则

- 将 Zotero 视为只读数据源，不得写入条目、标签、笔记或附件。
- 只使用位于 `http://localhost:23119/api` 的 Zotero Local API，禁止直接读取
  `zotero.sqlite`。
- 将附件复制到 `.work/jobs/<job-id>/source.pdf` 后交给 MinerU，Zotero 管理的文件保持只读。
- 在根仓库中保持 `.work/`、`output/` 和模型文件不受跟踪。
- PDF 解析必须在本地进行。译文只能通过当前活跃的 Codex 会话处理，不得增加翻译
  API、密钥或凭据。

## 支持的显示范围

- 阅读器面向电脑和平板横屏，正式支持的最小视口宽度为 `1024 CSS px`，包含该宽度。
- 更窄的窗口和手机仅尽力显示，不得把它们作为质量验收目标，也不得加入手机专用布局
  约束。
- 图、表和公式仍须保留与设备无关的换行和局部溢出保护。

## 必须执行的论文工作流

1. 运行 `pixi run pdf2html preflight`。默认使用 NVIDIA CUDA 和 `standard` 档位。使用 CPU
   时在 `pixi run` 后添加 `-e cpu`。预检和 `prepare` 使用同一环境和 `--tier`。
2. 运行且只运行一个选择器，例如
   `pixi run pdf2html prepare --item "Zotero 中的完整题名"`。
3. 从命令输出找到 `layout_report.json` 和纯源语言预览。逐项核对 `heading_outline`，并
   在 `1024` 和 `1440 CSS px` 下对照源 PDF 和 MinerU 块检查版面。确认元数据标题是唯一的
   H1，正文主节从 H2 开始，子节不跳级。通过校订文件重新生成预览和最终产物。
4. 如果确定性归一化仍不足，在 `.work/jobs/<job-id>/` 下创建 `layout_overrides.json`，
   且只能使用经过核验的
   `group`、`move`、`reclassify` 和 `drop` 操作。随后运行
   `pixi run pdf2html layout --job <job-id>` 并检查刷新后的预览。不得削弱或绕过过期
   哈希、页码、bbox 或块指纹检查。将 `reclassify` 的目标设为 `heading` 时，必须
   包含经人工复核、范围为 1 至 6 的 `level`。
   源 PDF 证实文本识别有误时，使用独立的 `text_corrections.json` 校正正文 `source`、
   图表题注 `caption_source` 或已有图表注释 `footnote_source`。每项绑定 PDF、MinerU
   与块指纹并记录核对原因。刷新布局后重新检查。
5. 只有完成视觉检查后，才能运行
   `pixi run pdf2html finalize-layout --job <job-id>`。该操作会锁定已审阅布局并创建
   翻译任务。
6. 阅读命令报告的 `translation_tasks` 目录下每一个 JSON 文件，查看旧译文复用结果。
7. 在命令报告的 `translations` 目录补全 `target: null`，保留既有译文及每个片段的 ID、
   原文和 `source_hash`。同一 Zotero 条目和 PDF SHA-256 的旧产物，可按角色、原文、
   原文哈希及受保护标记精确复用经校验的唯一译文。
8. 不翻译公式、代码、URL、引用标记或参考文献条目。受保护 token 必须逐字保留。
   术语须保持一致，并在第一次实质性出现时在中文术语后附英文原词。
9. 运行 `pixi run pdf2html build --job <job-id>` 生成候选，再用
   `pixi run pdf2html verify --job <job-id>` 校验。
10. 用 `pixi run pdf2html serve --job <job-id> --host 127.0.0.1` 预览候选，对照有代表性的
    源 PDF 页面，在 `1024` 和 `1440 CSS px` 下检查双语页面。发现缺陷后修复并重新核验。
11. 用 `pixi run pdf2html publish --job <job-id>` 发布。已有正式归档时，先阅读锚点和修订
    差异，再按用户授权使用 `--replace-revision <旧修订号>` 显式替换。

视觉检查使用项目的 `render-pdf` 和 `render-web` 命令；WSL 网页截图使用本地安装的
Playwright Chromium。首次安装运行 `pixi run install-browser`。

处理合集或标签时逐篇完成。新版解析按源 PDF、MinerU 版本、档位、运行配置和权重复用，
其他论文的成功结果在单篇处理失败后仍可继续使用。旧归档和原 PDF 副本继续供阅读器使用，
重新解析由新版任务完成，版面与文本校订以新版块为准。

## 科研知识库管理

- `<knowledge-root>/library/papers/<paper-id>/` 是 PDF2HTML 自动生成并验证的证据层，不得手工
  编辑、重命名或删除其中的 `paper.en.md`、`paper.zh-CN.md`、`paper.json` 或
  `media/`。
- 科研相关的人工内容写入 `<knowledge-root>` 下的 `notes/`、`knowledge/`、`projects/`、
  `inbox/` 和 `templates/` 等非生成目录；仓库说明、维护规则和论文索引可在对应位置
  更新。所有修改均须遵循 `<knowledge-root>/AGENTS.md`。
- 工具用法、配置和迭代记录按需在本工具仓库维护。科研工作确有需要时，才在对应科研条目中
  记录必要的工具信息。
- 关键知识结论必须使用标准 Markdown 相对链接，指向论文 bundle 中的具体块锚点；
  无法使用块锚点时须注明 PDF 页码。
- 每项关键证据必须明确标为“论文报告”“个人推断”或“已复现”。未经人工审阅的模型
  输出不得标记为已审阅知识。
- 新论文经校验并发布后更新论文索引。只有实际读过论文并核对证据后，才能为其编写结论性
  笔记。

## 代码、验证与提交

- 修改代码后运行与改动风险相称的检查，不得用跳过、降级或删除测试的方式换取通过。
- 提交前分别检查工具仓库和科研知识库的状态，保留用户已有且与当前任务无关的改动。
- 论文产物通过验证后，应及时在科研知识库单独提交。工具代码和根文档在任务完成后于
  工具仓库提交。
- 两个仓库的提交必须相互独立，提交信息使用简体中文。
- 除非用户明确要求，不得推送远程、创建标签或发布版本。
