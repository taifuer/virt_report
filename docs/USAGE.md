# 使用指南

[预览站点](../README.md#本地预览) · [部署与备份](DEPLOYMENT.md) · [采集范围](DATA_SOURCES.md) · [选题与发布](REPORTING.md)

## 安装与配置

生成报告需要 Python 3.11+、Git 和可写的数据目录。下面两种安装方式任选其一。已创建 `.venv` 可跳过第一条命令。

**从源码运行**：在仓库根目录执行。

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
cp -n .env.example .env
```

**从发行版安装**：从[发布页](https://github.com/taifuer/virt_report/releases)下载 wheel，并将同版本的 [config.yaml](../config.yaml) 和 [.env.example](../.env.example) 放在工作目录。以 1.1.0 为例：

```bash
python3 -m venv .venv
.venv/bin/pip install ./virt_report-1.1.0-py3-none-any.whl
cp -n .env.example .env
.venv/bin/virt-report --version
.venv/bin/virt-report --config ./config.yaml status
```

下文以源码安装为例。**wheel 用户须在子命令前指定 `--config ./config.yaml`**。应用从配置文件所在目录读取 `.env`，并以该目录为基准解析数据库及导出路径。已设置的环境变量优先。`scripts/`、测试和整站快照随源码分发。

| 配置项 | 用途 |
| --- | --- |
| `DEEPSEEK_API_KEY` | AI 撰稿及可选的业界网页检索，按使用量计费 |
| `GITLAB_TOKEN` | 可选，供 GitLab API 采集使用 |
| `METRICS_ACCESS_KEY` | 设置随机长密钥，供管理员查看运行状态 |
| `render.site_url` | 自建站点的公开地址，用于 RSS 和规范链接，在 `config.yaml` 中设置 |

## 生成第一份日报

```bash
.venv/bin/virt-report fetch --since-days 3
.venv/bin/virt-report status
.venv/bin/virt-report daily --no-fetch --require-ai --wait-for-coverage
.venv/bin/virt-report serve --host 127.0.0.1 --port 8090
```

访问 <http://127.0.0.1:8090/>。动态服务读取本机 SQLite；仓库里的 `site/` 是独立快照，启动空库时可用预览脚本浏览它。

## 采集与回填

首次采集可能下载整月的 qemu-devel mbox 和 KVM Git 历史。大跨度回填建议分段执行，通过 `status` 查看各来源的扫描结果。

```bash
.venv/bin/virt-report fetch --since 2026-11-01 --max-pages 20 --batch-key nov-backfill
.venv/bin/virt-report backfill-kvm --since 2025-01-01
```

`fetch --since` 使用站点本地日期，`backfill-kvm --since` 使用 UTC 日期，后者读取 KVM 的旧归档分卷。重复相同的 `--batch-key` 只重试该批次未完整的来源；更换日期窗口时换一个批次名。

| 命令 | 退出码 | 处理 |
| --- | --- | --- |
| `fetch` | 0 / 3 / 1 | 完整成功 / 部分成功或分页未完 / 失败。先核对失败来源，再续跑。 |
| 社区报告加 `--wait-for-coverage` | 4 | 关键来源存在已知缺口，本次未调用模型。补采后再生成。 |
| `industry-auto-publish` | 3 | 本期缺少可发布的材料，最新一期保持不变。 |

## 生成报告

不带日期时，`daily`、`weekly` 和 `monthly` 分别处理上一个完整自然日、ISO 周和自然月。重编历史报告前先确认对应窗口的采集覆盖，并[备份数据库](DEPLOYMENT.md#备份与恢复)。

```bash
.venv/bin/virt-report daily 2026-12-11 --no-fetch --require-ai
.venv/bin/virt-report weekly 2026-W49 --no-fetch --require-ai
.venv/bin/virt-report monthly 2026-11 --no-fetch --require-ai
```

- `--no-fetch` 复用本地采集数据，撰稿仍会调用模型。省略该选项时，报告命令从目标周期起点前 7 天开始采集。
- `--require-ai` 要求 AI 成稿通过校验，失败时保留原有正稿。省略该选项可生成供排查的模板稿。
- 只想试写时，用 `.venv/bin/python scripts/check_model_reports.py --live --period weekly`。脚本用内存副本生成试稿，结果保存在 `data/model-checks/`，会产生模型费用。

## 虚拟化业界周报

```bash
# 联网采集官方材料，写入私有目录
.venv/bin/virt-report industry-draft 2026-W49

# 补充付费检索并生成私有 AI 草稿
.venv/bin/virt-report industry-draft 2026-W49 --search --ai

# 自动核验和发布；已刊期次跳过重新采编
.venv/bin/virt-report industry-auto-publish 2026-W49

# 重编已刊期次，仅暂存修订稿
.venv/bin/virt-report industry-auto-publish 2026-W49 --stage-revision
```

采编记录在 `data/industry/drafts/<周>/`。排查缺稿时先看 `source-coverage.json`：各渠道是否正常、命中多少官方页面、补抓找回多少页面、多少事件通过日期核验。再看 `input-budget.json`（送入模型的材料）、`selection.json`（选取原因）和 `publication-checks.json`（按来源和片段编号还原的引文）。片段核验检查引文能否定位到原文，不判断中文转述是否准确。

人工编辑可参考[完整样例](../virt_report/content/industry/2026-W47.json)。校对 `brief.json` 或 `proposal.json` 后显式发布。将下面的 `YYYY-Www` 替换成尚未发布的期号；示例中的 2026-W49 已随包收录。

```bash
.venv/bin/virt-report industry-publish data/industry/drafts/YYYY-Www/brief.json --reviewed
```

修订稿位于同一周的 `revision/edition.json`，供编辑复核；`industry-publish` 仅允许首次刊登或原稿重跑。运行时正稿保存在 `data/industry/published/`，需单独备份。打包期次位于 `virt_report/content/industry/`；更正打包稿时，`supersedes_sha256` 让读取端仅对指纹匹配的运行稿采用更正，磁盘原件不变。

## Web、专题与静态快照

| 任务 | 命令（在项目根目录执行） |
| --- | --- |
| 预览现有快照 | `.venv/bin/python scripts/preview_site.py --port 8091` |
| 重建专题 / 社区搜索索引 | `.venv/bin/virt-report topics-refresh`、`.venv/bin/virt-report search-refresh` |
| 从完整数据库导出站点 | `.venv/bin/virt-report index` |
| 仅刷新现有快照的公共样式、导航、锚点与链接 | `.venv/bin/python scripts/refresh_static_presentation.py site` |

动态服务无需导出。`index` 使用当前配置和数据库写入 `render.output_dir`，默认是受 Git 跟踪的 `site/`。空库或旧库请改用独立导出目录。只改版式时用最后一条命令，保留快照中的历史正文。

## 原理文章维护

原理文章在 `virt_report/content/mechanisms.json` 登记。目录按 `groups → topics → articles` 组织；`overview` 可指定主题导读，`demo_anchor` 指定 ▷ 直达的交互演示。合并文章时保留旧 URL 和锚点。

正文从“序言”说明概念、用途与技术演变，沿具体操作解释源码、数据结构和执行顺序，最后总结适用条件和取舍。引用固定 tag、提交或规范，参考资料逐条列出。正文、图表和演示使用同一组地址、队列和状态。

Markdown 源文件位于 `virt_report/content/articles/`。二级标题的名称和锚点要与 `sections` 一致；编号由渲染器生成。以下是三类专用围栏的写法：

````markdown
## 序言 {#preface}

```baselines
```

```diagram iommu-address-path
设备 DMA 的地址转换路径
设备发起 DMA 后，IOMMU 将 I/O 虚拟地址转换为物理地址。
```

```component _iommu_lab.html
```
````

`baselines` 只在首节出现一次，`component` 模板须在文章的 `components` 中登记。图源放在 `virt_report/content/diagrams/`，提供 `accTitle` 和 `accDescr`，并在 `MECHANISM_DIAGRAM_NAMES` 中注册。用 Mermaid CLI 11.12.0 重建变更的 SVG。交互场景数据位于 `content/flows/`，检查单步、回退和重置后的状态，并保留无脚本可读的说明。

```bash
.venv/bin/python scripts/render_mechanism_diagrams.py --diagram iommu-address-path
.venv/bin/python -c 'from virt_report.config import load_config; from virt_report.render.render import render_mechanisms; render_mechanisms(load_config())'
```

## 会议内容维护

### KVM Forum

长期趋势在 `virt_report/content/kvm_forum_trends.json`。年度概述覆盖整届议程，每年精选 5–10 场有工程价值的演讲，依据原始讲稿，按问题、实现难点、方案、验证结果与后续工作组织。保留实验基线、条件和原始链接。

- `content/kvm_forum/YYYY.json`：年度议程、概述和 `review.talks`，含讲者、讲稿与核对页码。
- 同目录的 `YYYY.md`：以 `## 本届观察 {#preface}` 开始，演讲小节使用稳定 ID 和 `component talk-source-<ID>` 围栏。
- `.venv/bin/virt-report kvm-forum` 使用模型辅助分析议程标题。`--no-fetch` 复用已有标题，分析仍调用模型。仅渲染编辑稿使用离线导出。

### 论文收录与精选

```bash
# 对照官方录用名单，仅输出待核对记录
.venv/bin/virt-report conference-check --venue sosp --year 2026
# 按会议抓取 DBLP 标题，列出候选
.venv/bin/virt-report conference-catalog --venue osdi --from-year 2025 --to-year 2026 --list-candidates
# 复用本地目录，检查覆盖
.venv/bin/virt-report conference-catalog --no-fetch --venue osdi --from-year 2025 --to-year 2026 --coverage
```

`conference-check` 使用 `edition_checks` 中登记的来源，核对结果写入 `data/conference-checks.json`。`conference-catalog --no-fetch` 只跳过目录刷新；`--enrich-abstracts`、`--discover-dois`、`--enrich-affiliations` 仍会联网。`--sync-public-metadata` 会改写公开元数据。

在 `virt_report/content/` 中按以下顺序维护：

1. `paper_screening.json`：逐项记录保留、排除或待定的理由，保留集合与公开目录一致。
2. `conferences.json`：更新已核实的标题、单位、来源、点评和年度总结。保留稳定 ID，主链接优先使用会议、出版方或 DOI。调整收录时同步检查 `topic_links`。
3. `paper_readings.json`：单独维护精选解读，写明研究问题、实现机制、测试基线与适用条件。记录核对过的材料，原文以链接引用。

## 版本时间线

```bash
# 联网更新运行快照，默认写入 data/versions.json
.venv/bin/virt-report versions-refresh --from-year 2003
# 离线导出版本页
.venv/bin/virt-report versions-refresh --no-fetch --export
# 审核后更新随包分发的公开基线
.venv/bin/virt-report versions-refresh --no-fetch --update-bundled
```

`virt_report/content/version_notes.json` 保存有官方依据的中文要点，`version_topics.json` 维护 VFIO、virtio 与热迁移的版本关联。Virtio 规范单独在 `virtio_specifications.json` 与 `virtio_specification_notes.json` 中维护。修改文章中引用的源码版本时，单独复核正文和演示。

## 开发检查

```bash
.venv/bin/pip install pytest pyflakes
.venv/bin/python -m pytest tests/ -q
.venv/bin/python -m pyflakes virt_report tests
npm run test:models

# 浏览器检查：首次使用时安装依赖和浏览器
npm ci
npx playwright install --with-deps --only-shell chromium
npm run test:browser
```

浏览器检查自行启动并关闭本地快照服务。`npm run test:browser:review` 用于多尺寸审查，`npm run test:browser:full` 遍历全部场景和视图。已有 Chrome 时可设置 `PLAYWRIGHT_CHANNEL=chrome`；`BROWSER_ARTIFACT_DIR` 指定诊断目录。改动渲染或公开内容后，同步检查并提交对应的 `site/` 文件。
