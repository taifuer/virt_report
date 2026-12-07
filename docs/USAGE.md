# 使用指南

以下命令均在项目根目录执行，并使用项目虚拟环境。

## 安装与配置

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
cp .env.example .env
```

在 `.env` 中填写 `DEEPSEEK_API_KEY`。`GITLAB_TOKEN` 为可选项；生产环境还应设置随机长字符串 `METRICS_ACCESS_KEY`。数据源、模型、站点地址和调度时间由 `config.yaml` 管理。

## 采集与检查

```bash
# 采集近 3 天并重建线程
.venv/bin/virt-report fetch --since-days 3

# 从指定本地日期回填；max-pages 控制分页来源的上限
.venv/bin/virt-report fetch --since 2026-04-01 --max-pages 20

# 查看来源覆盖范围和最近采集状态
.venv/bin/virt-report status

# 回填较早的 KVM public-inbox epoch
.venv/bin/virt-report backfill-kvm --since 2025-01-01
```

较长回填建议分段执行并在每段后检查 `status`。qemu-devel 首次触及新月份时可能下载完整 mbox，KVM 历史回填也可能产生较大网络流量。

采集退出码为 `0`（完整成功）、`3`（部分成功或分页未完）和 `1`（失败）。调度器会重试尚未完成的来源；手动续跑同一批任务可重复使用 `--batch-key <唯一批次名>`。不要在不同回填窗口重复使用同一个批次名。

新采集的邮件和 GitLab 描述同时保存短摘要 `body_excerpt` 与最多 24,000 字符的净化正文 `body_text`。净化时去掉引用、邮件头和补丁 diff，保留分隔线之后的版本变更说明；超长正文保留开头与结尾，并标记省略部分。升级只为 SQLite 增加可空列，不删除原数据，也不自动重新抓取旧邮件。旧记录继续使用原摘要；GitLab 正文跟随对应时点的历史快照。

## 生成报告

```bash
# 默认生成前一个完整自然日、自然周或自然月
.venv/bin/virt-report daily
.venv/bin/virt-report weekly
.venv/bin/virt-report monthly

# 生成指定周期
.venv/bin/virt-report daily 2026-07-12
.venv/bin/virt-report weekly 2026-W28
.venv/bin/virt-report monthly 2026-07

# 复用数据库，不在生成前采集
.venv/bin/virt-report daily 2026-07-12 --no-fetch

# AI 失败时不发布正式报告，适合自动任务
.venv/bin/virt-report daily --no-fetch --require-ai

# 来源明确有缺口时暂不调用 AI，退出码为 4，供任务稍后重试
.venv/bin/virt-report daily --no-fetch --require-ai --wait-for-coverage
```

不带 `--require-ai` 的手工命令可生成模板内容用于排查，但不会覆盖正常报告，也不能绕过证据校验失败。自动调度要求有效 AI 结果；采集完整且确实没有活动时，不调用模型，发布明确的零活动说明。

证据卡片的 opening/latest/review 仍各限制为 600 字符，优先保留后文的约束或撤回语句；另外最多选两条中间讨论，每条 400 字符并附原文链接与时间。关键词仅用于选择阅读片段，不能证明补丁状态。所有证据均受报告期末约束。新增片段会增加后续模型调用的输入 token，但不增加调用次数；历史已发布报告不会自动重写。

## 虚拟化业界周报

「业界」直接展示最新一期。标题旁的「往期报告」打开周报目录（`/industry/archive.html`），在目录中点「最新一期」即可返回。每期也有固定地址 `/industry/YYYY-Www.html`。「业界概览」（`/industry/overview.html`）分为硬件、操作系统、虚拟化组件、云平台、产品五层。点击金字塔内的层名可跳到对应表格，查看代表产品和项目、提供方及核心技术。概览数据维护在 `virt_report/content/industry_overview.json`，独立于每期周报。社区周报继续跟踪补丁和 Issue，两者各自更新。原理目录可从「关于 → 虚拟化原理文章」进入。

北京时间周一 02:00，调度器开始采集上周一至周日的官方资料，通过日期与引文校验后自动发布。可以单独补跑某期，也保留手工采编入口：

```bash
.venv/bin/virt-report industry-auto-publish 2026-W48 # 已发布时只刷新栏目页面，不再次采集或调用模型
.venv/bin/virt-report industry-auto-publish 2026-W49 --stage-revision # 重编已刊期次，写入私有 revision/edition.json，保留线上原稿
.venv/bin/virt-report industry-draft                  # 仅采集，不发布，不调用付费模型
.venv/bin/virt-report industry-draft 2026-W48 --search # 显式增加付费官网检索，不撰稿、不发布
.venv/bin/virt-report industry-draft 2026-W47 --ai   # 另生成私有 proposal.json
# 手工出版时可填写 brief.json 或校对 proposal.json 后显式发布
.venv/bin/virt-report industry-publish data/industry/drafts/2026-W47/brief.json --reviewed
```

正式公告、项目发布记录以及带发布日期和原文链接的官方 RSS 摘要都可独立成稿。摘要能证实一项变化时可发一段简讯。原文首发日优先于订阅日期；提前公告按有明确依据的生效日入期，持续更新的页面按对应条目的日期入期。每段都要匹配采集到的引文。单个来源失败时仍可发布其他合格条目；整期没有合格条目返回 3，模型或导出异常返回 1，调度器按配置重试。

采编资料保存在 `data/industry/drafts/<周>/`：`research.json` 记录各来源的访问结果与原文，`selection.json` 逐条记录入选、排除或遗漏原因，`publication-checks.json` 保存引文校验结果。撰稿失败后，调度重试可在六小时内复用本期同一检索配置的材料；没有合格选题时下次重新检索。自动出版与人工底稿 `brief.json`、模型草稿 `proposal.json` 独立。将 `schedule.industry_auto_publish` 设为 `false` 可恢复只采编模式；清空 `industry_cron` 可关闭定时任务。

线上 Docker `scheduler` 直接读取官方 RSS、产品公告和项目 Release。国内固定来源包括阿里云 ECS 和真武 PPU 产品公告、腾讯云 CVM / 产品动态 / Agent Runtime 版本记录、华为云 ECS、火山引擎 ECS。只有月份的索引会进一步查找独立公告。华为云等站点返回访问验证页时，采集记录会标明失败。

服务器还会分别为阿里云、腾讯云、华为云、火山引擎、AWS、Azure 和 Google Cloud 调用 [DeepSeek Search / Fetch](https://api-docs.deepseek.com/zh-cn/guides/search/)。Search 按站点、技术主题和日期查找公告，Fetch 补读官方原文。Google Compute Engine 的发布记录按日解析，主站连接失败时改读 Google 中国官方文档；微软技术社区的 RSS 可通过文章 ID 核对首发时间。搜索结果的索引日期不作为事件日期。检索工具不可用时仍会使用固定来源。`schedule.industry_web_search: false` 可关闭自动任务的付费检索；普通 `industry-draft` 需显式加 `--search`。

独立工具使用 `DEEPSEEK_API_KEY`。一次采编最多 21 次 Search、14 次 Fetch；按每千次有效请求 5 元计，工具费上限为 0.175 元，撰稿另计。业界撰稿按来源轮流纳入材料，常规输入预算 32K，压缩节选后最多 64K（本地估算）。输出初始 16K；发生截断时保留同批证据，以 32K 重试一次。已刊期次的常规定时重跑不再检索或撰稿。

正文按资讯写作：交代谁发布了什么、与此前相比变在哪里、目前向谁开放；接口和配置只在解释变化时出现。不另设点评、复测建议或展望栏目。

以仓库内 `virt_report/content/industry/2026-W47.json` 为完整格式示例。按实际事件日选题，把同一事件的多方公告合在一起；性能数字注明测试方、基线和公开条件。正文使用稳定的事件名和来源键，页面按首次引用自动编号。每期最多十条，没有最低条数。发布会校验日期、引用与往期事件，更新本期、上下期导航、最新一期、归档和 RSS。运行时刊物保存在 `data/industry/published/`，跨主机迁移时连同该目录备份；打包的历史期次和静态导出均可离线查看。

打包的历史期次位于 `virt_report/content/industry/<周>.json`。若更正已经随包分发的运行期刊物，可在打包稿写明旧稿的 `supersedes_sha256`（原始 JSON 按键排序、紧凑 UTF-8 序列化后的 SHA-256）。只有完全匹配的旧稿才采用该更正；独立修订的运行稿仍优先，磁盘原件保留。同步更新业界栏目、RSS 和静态搜索快照。数据库备份只包含 SQLite，待审资料不进入站点或安装包。

## Web、专题与静态快照

```bash
# 启动 SQLite 驱动的动态站点
.venv/bin/virt-report serve --host 127.0.0.1 --port 8090

# 重建离线专题快照和已点评内容搜索索引
.venv/bin/virt-report topics-refresh
.venv/bin/virt-report search-refresh

# 导出完整静态站点到 site/
.venv/bin/virt-report index

# 预览 Git 中的静态快照
.venv/bin/python scripts/preview_site.py
```

动态服务直接读取 SQLite，不要求每次报告生成后全量导出。只有执行 `index`，或设置 `schedule.auto_export: true`，才会刷新完整 `site/` 快照。

搜索按“原理讲解、交互演示、相关论文、版本与规范、社区议题”分组。原理与演示检索标题、简介、章节与演示场景，不重复收录旧链接跳转页；嵌入演示仍归属所在原理文章。论文检索标题、中文介绍、点评、单位、主题和会议年份；版本检索正式功能版本的发布要点及 Virtio 各阶段规范，使用与版本页相同的离线快照。论文和版本结果直达条目，超过五条时折叠其余结果。

纯静态预览通过浏览器本地索引支持以上四类内容，关闭 JavaScript 时保留目录入口。动态服务另外检索社区报告索引；即使社区索引尚未生成，其他四类仍可搜索。项目、类型、架构与排序只作用于社区议题。搜索不联网、不调用模型，不从 DOI 或版本号推断论文已被实现。

升级专题分类或条目链接规则后，执行一次 `topics-refresh` 和 `search-refresh` 更新社区派生索引；原理元数据随代码加载，修改后需重启动态服务，静态页则重新导出。不需要重新调用 AI。导出前确认数据库含有要保留的全部报告，不要用较旧的本地数据库覆盖较新的静态快照。

预览脚本默认监听 `127.0.0.1:8091`，禁用浏览器缓存，避免修改公共导航后仍显示旧 HTML；可用 `--port` 指定其他端口。它不启动采集或调用 AI。

若本地数据库较旧，仅需给现有快照更新共享导航、页脚、条目锚点、报告回链和静态资源，可执行 `.venv/bin/python scripts/refresh_static_presentation.py site`。此脚本不读取数据库、不改报告正文，也不代替完整数据导出或专题分类重建。

## 原理文章维护

原理内容按以下四组编排；`mechanisms.html` 在介绍下展示已发布内容的入口，正文沿用相同顺序：

| 分组 | 专题顺序 |
| --- | --- |
| 架构与组件 | 虚拟化基础 → Libvirt 原理 → QEMU 原理 → KVM 原理 |
| 虚拟化机制 | CPU 虚拟化 → 内存虚拟化 → 设备与 I/O 虚拟化 → 中断虚拟化 |
| 运行与管理 | 虚拟机启动 → 热迁移 → 热插拔 → 热升级 |
| Linux 基础 | Linux 内核 |

目录只显示已有正文的专题及其主归属篇数，未发布的专题和分组不对读者展示。主题保留标题、简介和概要入口，细分文章默认收起，通过紧邻标题的独立箭头按钮展开；按钮不重复显示篇数，无障碍说明保留动作与主题名称。只有一篇的主题不增加折叠。顶部目录、直接访问锚点和前进后退会展开对应主题。关闭 JavaScript 时仍显示完整文章列表。标题层级用字号和间距区分，同一分组内左侧对齐，不增加颜色条或逐级缩进。

专题标题链接概要或覆盖该专题的主文章，列表不重复展示入口文章。每篇文章独立成页，桌面端右侧显示本文目录，不增加左侧跨文章导航。文章正文应独立解释主要机制，仅在强关联的位置链接具体细节；不添加通用延伸阅读清单。源码、规范和论文依据保留在参考资料中。

重复导读已整合到对应主文章：`vm-startup.html` → `libvirt-domain-start.html`，`live-upgrade.html` → `qemu-cpr-transfer.html`，`kvm-internals.html` → `kvm-vcpu-run.html`。动态服务返回 308，静态导出保留跳转页面和无脚本入口；旧章节锚点在目标文章中保留，不重复计入文章数量。

文章位于 `mechanisms/`，完整清单、顺序和篇数统一以 `virt_report/content/mechanisms.json` 为准，跳转页不计入。分类按文章主要解释的对象确定：KVM 创建、执行、跨 CPU 协作、时间、嵌套和 MMU 实现归 KVM 原理；QOM、地址空间、AIO 和 TCG 归 QEMU 原理。CPU、内存虚拟化保留跨组件机制说明，设备接口、后端和 DMA 归设备与 I/O。

启动专题从 Libvirt 管理流程进入 QEMU 整机启动；`kvm-vm-creation.html` 在 KVM 原理中说明 VM fd、memslot、irqchip 与 vCPU 的创建。Linux 基础从用户空间、内核空间与资源机制展开，`linux-boot.html` 跟踪固件、内核、initramfs 和 PID 1，再分篇介绍进程、内存、中断和 I/O。

热迁移概要讲预拷贝和状态交接，Libvirt 专篇讲常用命令、控制与数据通道及迁移流程。热插拔概要同时覆盖设备、CPU 和 DIMM，细分文章解释 PCIe 与 x86 vCPU。热升级入口为 `live-upgrade-overview.html`，说明 QEMU、KVM 和直通设备交接的范围；CPR 与 Orthus 专篇保留具体实现与论文证据。

交互演示嵌入对应文章，在解释机制的位置展示，不再单独占一组目录或维护重复正文。QEMU 内存映射、KVM halt、大页、TCG 及各 I/O 模型保留原有交互与无脚本说明。公共 Mermaid 图在构建时转为本地 SVG，支持全屏缩放；文章和演示不依赖外部图表服务。

文章页脚显示元数据的 `reviewed_on`，表示针对文中源码、规范或论文依据的技术复核日期。仅调整排版、措辞、搜索索引或导出快照时，不自动刷新该日期；首次发布与产品更新记录应从实际 Git 历史核验，不能用技术复核日期替代。新增实验须说明执行位置、前提、观察口径和恢复方法，区分“代码可运行”“接口已核验”与“虚拟机上已测量”。内存虚拟化文章中的首次触碰程序由测试编译运行。

`virtio-gpu.html` 嵌入 OpenGL 绘制、H.264 解码和 NV12 编码三个离线场景，可播放、单步、回退、重置与全屏演示；原 `virtio-gpu-execution.html` 跳转到该文章。命令包和图像资源随步骤变化，流程总览、关键结构、源码路径共用状态。固定 QEMU 10.2、Linux 6.18、Mesa 25.0、virglrenderer 1.2，区分已接通的渲染主线与需要额外初始化的 VirGL video 扩展；普通 QEMU GL 配置不自动提供视频加速支持。

`mechanisms/qemu-virtio-blk.html` 嵌入磁盘 I/O 演示，原 `virtio-blk-read.html` 跳转到该文章。读取与写入分别从 Guest 的 `pread()` / `pwrite()` 出发，固定一次 4 KiB 直接 I/O。流程总览显示系统调用、共享队列、后端处理、中断递送与应用返回；源码路径展示关键函数及异步边界。队列机制单独保留 8 个步骤：准备描述符、发布请求、设备取链、读写缓冲区、写回响应、填写完成项、发布完成、回收描述符。该视图以描述符回收为终点；阶段导航和计数采用队列自己的进度。三种视图共用完整状态轨迹，队列视图按里程碑取快照，不修改底层因果顺序。支持单步、播放和回退，URL 保留步骤、视图和 `operation=write`。

队列视图初始显示“准备前”，三个描述符未填写、索引为零，不计入 8 个操作步骤。请求占用使用中性背景，仅本步操作高亮；回收后的旧环项仍保留并淡化，避免误解为回收必须清空内存。

默认的本地 virtio-blk 场景固定 Linux 6.18 / QEMU 10.2、split ring、ioeventfd / irqfd、raw 文件与 `aio=threads`；一次应用调用形成一个 bio / 块请求是配置假设，不推广到普通文件或任意 I/O。Guest 直接 I/O 与宿主 `cache.direct=off` 分开说明。VMX 软件中断路径明确区分 irqfd、MSI 路由、LAPIC pending、成功 VM-entry 注入与 Guest 回调，未启用 APICv / posted interrupt。此场景读数据描述符带 WRITE，写数据描述符不带 WRITE，成功 used.len 分别为 4097 / 1；普通写的完成不保证持久化。动画不代表实测时延；无 JavaScript 时保留默认本地读取的阶段说明，切换后端、操作与完成要求需要 JavaScript。

演示顶部选择设备接口与后端：本地 virtio-blk、QEMU virtio-scsi、QEMU librbd、SPDK vhost-blk 与 vhost-scsi；五种路径均可选择读取或写入，共十个独立场景。顶部统一显示一段流程概述，初始化细节放入“当前场景配置与源码版本”。切换场景会更新步骤、队列布局、执行上下文及源码路径，并回到当前视图的起点；切换视图时按已有进度定位对应步骤或队列里程碑。URL 的 `backend` 参数支持恢复选择。SPDK 固定轮询与 NVMe 路径，QEMU 只承担控制面；Ceph 展示到 QEMU / librbd 的异步接口与完成回调边界，不模拟集群内部。演示与 SPDK 专文互相链接；设备初始化、Packed 队列及中断实现继续由对应原理文章说明。

选择“写入”后，在同一播放器中选择“写入完成要求”，URL 以 `completion=ordinary|flush|fua` 表示。普通模式默认省略该参数；本地 virtio-blk 支持普通写与写后 FLUSH，本地 virtio-scsi 支持普通写与 FUA，RBD/SPDK 暂不提供未经核验的同步组合。`disk-completion-model.js` 在既有轨迹上添加完成条件及缓存保证，不再在正文下方放第二套持久化播放器。旧 `#persistence` 章节保留接口契约说明。

FLUSH 模式在普通写 R1 返回后显式发起刷新请求 F1，两个请求各自发布与回收，不能把刷新画成所有 WRITE 都自带的一步。FUA 模式从已构造的 `REQ_FUA` 块请求 R1 开始，经 SCSI CDB 和 QEMU 后端同步，到上层块请求完成为止；它不是完整的 `O_DSYNC` 用户态调用轨迹，Linux 在调用尾部仍可能执行额外同步。普通写、Guest O_DIRECT、宿主 direct I/O、后端同步和稳定存储保证分别解释，不把持久化等同原子性。

点击阶段从该阶段的第一步开始；流程总览的播放与单步经过同一条轨迹，计数和填色表示阶段内进度。关键结构单独呈现描述符表、缓冲区、available ring 与 used ring；点击 `addr` 可关联缓冲区，反向点击缓冲区地址可定位描述符。

网络演示只选择后端与 TX / RX，公开页面提供八条成功路径，不再提供异常条件或 A/B 观看顺序。普通 TAP TX 先提交宿主网络栈，再发布 used、通知 Guest 并回收链；完成不表示物理网卡发完或远端收到。DPDK 的独立 mbuf 与 Guest 链保持不同生命周期。源目录中的异常案例与并行事件元数据仍用于回归校验，不作为页面的额外选择。

离线场景以 `virt_report/content/flows/virtio-blk-read.json` 为基础，`operationVariants.write` 保存本地写路径差异；`qemu-io-variants.json` 与 `spdk-io-variants.json` 保存其他后端已核验的读写差异。Python 在导出时构建完整场景目录，模型 `getScenario(base, operation, backend, catalog)` 返回独立副本。逐步状态模型与界面分别为 `virtio-blk-read-model.js`、`virtio-blk-read.js`。`callPaths` 按执行上下文组织固定源码链接，不能把通知、工作线程、协程恢复或完成回调串成跨上下文的普通函数调用链。修改场景须同时核验函数、缓冲区权限、发布顺序与各实现的完成长度；展示由静态数据驱动，不调用 LLM 或读取本机源码仓库。需要检查浏览器交互时，先启动本地服务，再使用已安装的 Playwright：

```bash
node scripts/check_virtio_blk_read_browser.cjs http://127.0.0.1:8090
node scripts/check_disk_completion_browser.cjs http://127.0.0.1:8090
node scripts/check_execution_demos_browser.cjs http://127.0.0.1:8090
node scripts/check_memory_mapping_browser.cjs http://127.0.0.1:8090
node scripts/check_walkthrough_interaction_browser.cjs http://127.0.0.1:8090
node scripts/check_completion_boundaries_browser.cjs http://127.0.0.1:8090
node scripts/check_virtio_gpu_rendering_browser.cjs http://127.0.0.1:8090
node scripts/check_walkthrough_style_browser.cjs http://127.0.0.1:8090
node scripts/check_walkthrough_density_browser.cjs http://127.0.0.1:8090
node scripts/check_walkthrough_global_browser.cjs http://127.0.0.1:8090
node scripts/check_walkthrough_wide_layout_browser.cjs http://127.0.0.1:8090
node scripts/check_source_presentation_browser.cjs http://127.0.0.1:8090
node scripts/check_mechanism_directory_browser.cjs http://127.0.0.1:8090
node scripts/check_inline_disclosures_browser.cjs http://127.0.0.1:8090
node scripts/check_back_top_and_badge_browser.cjs http://127.0.0.1:8090
# 非默认安装位置可通过 PLAYWRIGHT_MODULE 指定；VBR_SCREENSHOT_DIR 可保存检查截图。
```

以下按历史演示入口说明场景，CPU、内存、中断和 virtio-gpu 的旧 URL 会跳转到承载演示的原理文章；各场景使用独立、可回退的离线状态：

- `network-io.html`：QEMU+TAP、内核 vhost-net+TAP、DPDK vhost-user+PMD、硬件 vDPA 各自收发，以及 QEMU RX 缓冲区不足和 TX 背压。Guest RAM 拆分描述符表、available ring、used ring 和报文缓冲区；字段视图显示 `addr/len/flags/next`、索引和访问权限，并将填写环项与发布索引分开。
- `memory-access.html`：RAM 主菜单保留缓存命中、页表遍历、Guest #PF 和首次补建 EPT；后备页换入、已有映射的脏页写保护归入仅在 RAM 分类显示的折叠进阶入口。设备分类对照 QEMU 回调、KVM 内核处理、VFIO 物理 BAR 和 ivshmem 共享 BAR2。两个直接访问场景共用 GPA / HPA / offset / 落点摘要，明确 HPA 既可以指向设备窗口也可以指向 RAM；没有逐次 QEMU 回调不等于物理设备直通。正文区分 Guest 资源发现、QEMU MemoryRegion 配置与 KVM 退出分派。CPU BAR 访问与设备 DMA 的 IOMMU 路径分别解释。
- `cpu-execution.html`：普通 ADD、Guest 系统调用、内核处理 CPUID 和返回 QEMU 的 MMIO 使用同一 vCPU 执行时间线，持续显示指令、寄存器、CPL、VMX 状态与 `KVM_RUN` 交接。普通指令不画成“物理 CPU 把请求交给 Guest”。“等待与唤醒”组并列 HLT 截获后阻塞与 Idle Passthrough 两个固定预设：后者关闭 HLT exiting，硬件等待不改变 KVM 的 RUNNABLE / 宿主 TASK_RUNNING；另固定跨 CPU 的 APICv posted 唤醒，不宣称任何事件都免退出，也不混入 MONITOR/MWAIT。两者共用执行状态、VM-exit 次数、宿主线程与 KVM_RUN 摘要。源码视图区分事先配置、另一 CPU 的中断提交和目标 CPU 的硬件执行；两个定时休眠场景继续区分 Guest 任务、vCPU 和宿主调度状态。`kvm-vcpu-halt.html` 同步解释区别，原轮询实验仍限定在 HLT 被截获的路径。
- `interrupt-delivery.html`：主菜单分软件后端与直通设备。QEMU 直接提交 MSI；DPDK vhost-user 直接写 callfd，经 KVM irqfd 分别走软件注入和 APICv posted 交付。直通设备的“MSI-X · 宿主转发”与“MSI-X · VT-d posted”都使用 MSI-X，由平台能力、配置和路由决定后续递送，不按设备类型或逐次 I/O 选择。普通宿主转发进入 KVM 后仍可使用 CPU 侧 posted；vCPU 暂时未运行时维护 PID、pending 与唤醒，不等于自动切回普通 IRTE。明确谁写 PID.PIR，QEMU 配置面不进入 DPDK 逐次通知链。通知抑制、IF 等待、MSI-X PBA 保留在默认收起的进阶入口，旧场景 URL 自动展开对应入口。通知、pending、注入准备、Guest 接受与队列消费分别推进，不表示多次独立完成通知。
- `gpu-execution.html`（《GPU 命令执行：直通与共享虚拟化》）：五个场景——VFIO PCI 直通 AMD Vega10 / SDMA 4.0 的上传与读回、旧代 Skylake GVT-g mdev 的 BLT 复制、AMD MI300X / SDMA 4.4.2 的 VF 上传，以及 NVIDIA SR-IOV + mdev 的实例创建与作业完成。前三类跟踪命令、映射、数据、fence 与应用等待；GVT-g 额外展示 BAR0 / ELSP 捕获、审核、影子上下文、宿主调度及 BAR2 的部分直映。SR-IOV 将 PF 管理与 VF 快路径分开。NVIDIA 组合只展开公开接口，内部寄存器与调度保留为未展开区域；可选通知明确限定为软件 eventfd / irqfd 分支，不把一次 CUDA event 等同于一次中断。正文附方案对比和五份独立 libvirt XML 示例，区分 PCI BDF、mdev UUID、托管与厂商驱动绑定。演示未经对应 GPU 实测，代码基线与厂商部署支持矩阵分开说明。
- `virtio-gpu-execution.html`：通过 controlq 的 SUBMIT_3D 跟踪 VirGL 图形与视频命令，展示输入资源、宿主执行结果、fence 响应和应用消费。视频场景明确以 VMM 已接通 VirGL video 为前提。

它们共享 `execution-model.js`、`execution-demo.js` 和 `_execution_lab.html`，数据放在 `content/flows/` 对应 JSON。场景以 QEMU 10.2 / Linux 6.18 为基础，CPU、内存和中断选取 Intel VMX/EPT 主线；网络 DPDK 路径另固定 24.11。流程总览保留完整顺序，关键结构视图按 `focus` 取累计快照。网络的 `network_queue.py` 生成结构化 `queueState`，不再从中文说明中正则推断描述符和环状态；磁盘模型也提供 typed queue 快照，两者复用 `walkthrough-components.js` 的描述符、环与缓冲区组件，保留各自协议字段和布局。URL 的 `scenario`、`view`、`step` 可恢复选择；无 JavaScript 时保留全部场景的文字流程。放大查看优先使用浏览器全屏，不支持时使用页内覆盖层。`EXECUTION_SCREENSHOT_DIR` 可保存浏览器回归截图。

总览只保留跨层流程及描述符链、avail/used 索引与空闲数摘要，不叠放完整队列表和缓冲区卡片；完整字段集中于队列机制／关键结构视图，切换时保留进度。两个视图使用同一份状态快照。

网络中相互独立的后续路径使用 `parallel` 元数据：`after` 指定共同前序的终点，两个 `branches` 分别列出有序步骤。QEMU / vhost-net 在 TAP 接收报文后，分开展示 TX 队列完成与宿主网络转发；DPDK 在 vhost 接口返回后，分开展示 Guest 中断处理与 PMD 发送或宿主 mbuf 释放。硬件 vDPA 的 used 依赖设备结束使用 Guest 缓冲区，不假设厂商内部复制或物理发送的具体顺序。界面可选择先观察任一分支，URL 的 `order` 保存选择；分支内顺序保持不变。模型按每个事件的字段、节点和队列差分重放，提前查看转发不能带入未来的 used 或回收状态。校验要求分支完整且不重复覆盖共同前序之后的步骤，阶段不能跨越分叉边界；回归测试核验两分支无冲突写入、两种观察顺序的终态一致。无 JavaScript 时也分别列出两条路径。

当前步骤说明统一放在图形上方，标题与一段连续说明并列，手机按阅读顺序堆叠；图形使用完整正文宽度。放大时说明移至图形旁，保留可滚动的绘图区。说明不裁切、不重复堆放源码链接。源码集中于“源码路径”视图，按 `callPaths` 展示上下文、关键函数或指令和异步交接；函数节点使用横向箭头连接，空间不足时自然换行，不裁切函数名。节点只显示函数名，文件位置放在链接提示中，固定提交和准确行号保留在跳转地址中。箭头统一表示关键执行顺序，不重复显示“调用”等文字；已核验的关系保留在悬停提示和无障碍说明中。返回路径与通知、线程、回调入口按上下文说明。可选的 `flow`、`relations`、`entry` 元数据在导出时校验，不能依据正文推测。当前步骤的补充依据也留在该视图。`source.kind` 区分函数/汇编与规范、参考资料、硬件包格式，后者单独显示，不编号混入调用顺序。实现来源固定提交；硬件执行、规范约束及跨线程通知不能伪装为 C 函数调用链。

执行域使用显式 `component` 区分 Guest、KVM、QEMU、Host kernel 与物理硬件；KVM 是宿主内核子系统，独立呈现是职责划分，不是另一个操作系统。Guest 节点通过 `badge` 标注用户态或内核态。当前路径未展开或仅参与初始化的组件以 `nodes: []`、`note` 放在下方职责说明中，不虚构动画节点或必经连线；所有真实节点仍须恰好归属一个域或内存区。磁盘各后端同样补齐职责边界，例如本地读可命中宿主页缓存，SPDK 不走 QEMU 块层，Ceph 不冒充本地物理磁盘。

GPU 直通明确分开命令内存、门铃与完成：Guest AMDGPU 写 GTT 中的 ring / IB，再经预建 EPT 写可直接映射的 doorbell BAR；物理 GPU 自行取命令并进行数据传输，系统内存 DMA 使用宿主 IOMMU 映射。宿主设备绑定 `vfio-pci`，不由宿主 AMDGPU 逐命令调度；普通 MSI 经 VFIO eventfd、KVM pending 和 VM-entry 注入进入 Guest 驱动。GVT-g 则显式经过 KVM 捕获、QEMU VFIO region 与宿主 i915/GVT-g 审核调度，不能沿用整卡直通的快路径。

同一组件还嵌入 `libvirt-domain-start.html#lifecycle`，串起冷启动、暂停恢复、正常关机和强制停止，不新增主分类。对应数据为 `vm-lifecycle.json`，页面映射由 `execution_demos.DEMO_PAGES` 维护。生命周期内容固定 Libvirt 12.0.0、QEMU 10.2.0 与 Linux 6.18，区分命令返回、客户机状态、应用就绪与宿主资源回收。`disk-persistence.json` 保留独立核验资料，但磁盘页不再用 `persistence-scenario` 等参数维护第二个交互状态；读写与同步要求统一由主播放器选择。

七个演示共用 `walkthrough.css`、`walkthrough-components.js` 与 `walkthrough-fullscreen.js`，统一场景选择、视图切换、播放控制、进度、说明栏和节点卡片。总览和源码视图按 `execution-phases.json` 中的流程阶段导航，单步与播放保留阶段内全部操作；关键结构视图只停在结构相关的状态。当前操作、技术细节和磁盘缓冲区归属合成一段说明，图上的交接不再另起一行复述。配置与源码版本位于演示下方；全屏入口位于选择区，退出后保留场景与步骤。

`execution-layouts.json` 或场景内嵌的 `layout` 只描述组件归属；位置由共享 `componentLayout` 固定为 Guest、KVM、QEMU、Host kernel、物理硬件。磁盘、CPU 执行位置和其他场景均使用这套布局，背景组件保留原位说明，不再移到底部。独立的宿主用户态后端、外部网络保留单独标题，不作为 QEMU 或物理设备的子组件。桌面等宽五列，平板三列、手机两列，始终保持相同阅读顺序；列顺序不代表数据必须逐级转发。连线使用 `walkthrough-routing.js` 避开结构，数据、通知、控制切换和地址映射采用不同图例。修改布局须保留实际归属，不能把页表、宿主后备页、硬件中断状态或 GPU VRAM 都标成 Guest RAM。

共享队列统一使用 `Descriptor table`、`Buffers`、`Available ring`、`Used ring` 四块区域。`Free descriptors` 属于描述符分配状态；准备描述符不会让 Used ring 高亮，响应/status 也属于指向的缓冲区而非 Used ring。浏览器回归检查所有场景逐帧布局、七篇的计算样式、320–1440px 响应式、下拉箭头及两种全屏方式；virtio-gpu 另检查命令与图像状态切换。

`execution-selectors.json` 将场景入口与技术状态分开维护，新 GPU 演示将对应 `selector` 内嵌在自己的场景文件中。网络按后端与发送／接收选择，仅在相应路径下展示背压或缓冲不足；内存先选 RAM / MMIO，再按具体处理路径分组；CPU、中断使用分组预设；GPU 先选整卡直通、mdev、SR-IOV VF 或 SR-IOV + mdev 组合，再选择该路径已实现的操作。每个场景必须恰好被收录一次，界面只提供已核验的组合。网络总览从一次 18 B UDP 载荷的应用收发开始，区分用户缓冲区、Guest 协议栈与队列，以及本地后端；关键结构视图不逐步展开系统调用。应用返回、队列完成和网络交付分别解释，不能用 TX used 表示远端收到，也不能把驱动补充 RX 空间画成等待应用读取之后才进行。

单选择器或不带方向控件的分类分组可标记 `advanced: true`，移入折叠入口，不占主菜单的正常路径。分类中的进阶入口只在当前分类显示，切走时关闭并隐藏；旧场景链接会选中正确分类并展开对应入口。每个分类必须保留主路径，仍不支持进阶分组与收发方向控件自由组合。场景 ID、状态机、无 JavaScript 文本与 URL 恢复均保留；新增入口需测试主路径切回、分类切换、旧链接自动展开和三个视图的状态一致性。

`qemu-vm-startup.html` 固定 Q35 / SeaBIOS / 磁盘冷启动，分别说明 BIOS 文件、高端 ROM 与低端别名、复位寄存器、首次 VM-entry、固件远跳转，以及引导程序 → Linux 内核 → PID 1 用户态的交接。精确指令字节只对应固定 QEMU 随附固件；不能将同名发行版固件、OVMF、`-kernel` 或迁移恢复当成同一入口。两张 Mermaid 图与源码模板一起维护。

vIOMMU 的演示展示客户机页表、宿主映射与 IOTLB 同步；嵌套 VMX 的演示展示 VMCS01/12/02 和退出处理归属。VFIO 设备热迁移以 AMD GIM 为例，并排跟踪源、目的两端的客户机 RAM、VF 显存与硬件状态；读者可以对照设备预拷贝、仅停机拷贝和运行中取消。

后续可聚焦 guest_memfd 的私有/共享内存转换、virtio-fs 的文件请求与缓存一致性，以及增量备份的 dirty bitmap 继承与恢复验证。ARM 暂缓；目录不加入尚未成文的入口。优先补足具体过程和失败边界，避免重复已有概述。

文章元数据在 `virt_report/content/mechanisms.json`。正文可以使用 `render/templates/` 中的 HTML/Jinja 模板，也可以使用 `content/articles/*.md`。元数据的 `source` 与 `template` 二选一，按内容与组件需求选择，无需统一迁移。两种格式最终都生成 `site/mechanisms/*.html`，不在浏览器中解析 Markdown。

原理栏目以独立文章为入口。各篇首节统一用「序言」，在首段介绍主题，再给出具体场景。正文解释关键决策和实现；末节标题用「总结」，交代结果或工程取舍，源码与参考资料附在其后。文末资料使用一个连续列表，每条只链接一份资料，名称写明项目和具体机制（例如「Linux KVM：按 VMX 退出原因选择处理函数」）。有源码对照表时，每行也只列一个入口。演示里能逐步查看的源码，无需在文末再罗列一遍。已有结论优先移到总结，不重复回放流程。正文、交互和离线图沿用同一实例时，队列大小、请求编号、索引与采样单位必须一致。本轮逐篇核查的处理决定见[原理文章检查记录](principles-review.tsv)。篇幅随主题调整：

| 栏目 | 优先呈现的内容 |
| --- | --- |
| 架构与组件 | 用一张图标清组件职责，正文沿一次调用读源码。QOM 对象生命周期、Libvirt RPC 分派适合这种写法。 |
| 虚拟化机制 | 队列发布与回收、地址翻译、中断交付可让读者逐步操作。正文解释每一步由谁执行、何处可见，以及不同实现的取舍。 |
| 运行与管理 | 用时序图解释源、目的两端的状态变化。启动、迁移、热升级仍需文字交代前提与交接条件；可切换的行为再做成演示。 |
| Linux 基础 | 用一次启动、一次缺页或一笔 I/O 串起子系统；状态、地址关系用静态图，比较策略用表。 |

按读者要完成的事决定篇幅，同一栏目可以混用以下写法：

- **对照资源或职责**：用图标出参与者，用表列出差异。《虚拟机热插拔》对照网卡、CPU 和 DIMM 各自何时可用、何时可回收；正文只补充异步事件、失败条件等图上看不到的信息。
- **观察状态变化**：演示放在第一次需要它的位置。《Virtqueue：Split 与 Packed》从四槽实验进入两种布局；练习步骤只写一次，关闭脚本仍能读到操作结果。图注说明如何读图，正文解释变化的原因。
- **查源码或执行操作**：保留读者能查找、复制和核验的内容，如 Linux 缺页的分支条件、KVM 的退出原因与返回值、Libvirt 迁移的命令和双端检查。总结提炼实际判断，不重播流程。

合并或移动章节时保留旧 URL 和章节锚点，正文、右侧目录与搜索索引同步更新。不为达到章节数或字数补写段落。

交互嵌入对应文章，保留可直接阅读的静态说明。带可操作演示的文章设置 `demo_anchor`，指向演示标题、组件或紧邻组件的小节；点击目录里文章标题旁的 ▷ 即可跳到演示，读屏器会读出文章名和“交互演示”。仅有静态图、放大或目录折叠的文章不设此字段。一篇有多段演示时，指定主要入口。

Markdown 使用普通段落、列表、表格、链接及代码块。每个二级标题写成 `## DMA 地址转换 {#translation}`，名称与元数据 `sections` 一致，首节 ID 为 `preface`。三级标题不手写编号；需要保留既有锚点时可写 `### 缓存失效 {#stable-anchor}`，未指定时沿用自动子标题锚点。特殊代码块用于嵌入现有组件：

````markdown
## 序言 {#preface}

正文使用 Markdown 编写。

```baselines
```

```diagram iommu-address-path
设备 DMA 的地址转换路径
图的说明文字，同时用于无障碍描述。
```

```component _iommu_lab.html
```
````

`baselines` 只在首节出现一次；`diagram` 名称须已注册，并生成对应离线 SVG；`component` 模板须列入该文章元数据的 `components`。Markdown 正文不执行 Jinja，也不直接解析 HTML，需要交互时复用独立的 HTML/CSS/JS 组件。普通代码块始终作为示例显示。新增渲染依赖通过 `.venv/bin/pip install -e .` 安装；旧文章无需批量转换，后续修订按实际需要选择格式，并保留 URL 和锚点。

共用阅读样式为 `mechanisms.css`，每篇的交互脚本与样式由元数据指定；纯正文与图表文章可省略 `script` / `stylesheet`，不加载空脚本。元数据 `groups` 定义分组，`topics[].group` 指定分组，文章 `topic` 指定主归属；可选的 `topics[].overview` 指定导读文章 slug，省略时专题标题不跳转，全部文章以完整标题列出。增加已审核文章后，会自动进入目录并显示篇数。内容注明固定源码版本或论文依据，不随日报生成，不调用模型。

核验实现时读取指定 tag/commit，不切换或覆盖已有源码工作区。交互是明确标注假设的教学模型，不是实际迁移跟踪或性能预测。
内存迭代演示采用带单位的轮次近似，停机附加开销为明示的示例值，不等同于 QMP 测量结果；
内存迭代与迁移流演示显示源端、传输通道与目的端；传输动画到达后才更新接收状态，支持暂停、后退和重置。
右上角可打开全屏演示窗口，退出保留已完成步骤。内存默认 8 GiB，可选 4 / 8 / 16 GiB；带宽、脏页速率与停机目标可调，修改参数后从初始状态重新计算。
迁移流演示用具体 RAMBlock、页偏移和 section ID 展示字段编码，省略的数据明示为省略，不作为可导入快照或真实抓包。
`migration-wire-layout.svg` 是手工维护的字段布局图，与 Mermaid 时序图分开管理；修改标志或字段时需同时核对对应固定版本源码和回归测试。
字段布局图在正文内完整等比显示，点击后可适应窗口、适应宽度或手动缩放；公共查看器为 `mechanism-viewer.js` / `.css`，无 JavaScript 时仍可查看完整图与原始 SVG。
MultiFD 演示可改变通道数与慢通道，分别观察发送侧完成和目的端接收屏障；演示步数不表示实测时间。
网卡演示固定 QEMU 后端，切换设备接口并逐步观察描述符、通知、数据和完成处理。
virtio 模式默认显示环槽、描述符表、链链接和数据缓冲区的交互图，可局部步进或放大；圆形表示索引循环，实际环槽为连续数组。可选择起始索引 0 / 3 / 65535 检查环槽与 16 位计数器回绕；完成后旧环项保留，缓冲区由驱动回收。DPDK 文章固定 24.11 的普通同步复制路径，区分客户机 used、PMD 接受与硬件完成。
发送篇另含通知竞态步进演示：比较恢复通知后复查、错误地省略复查，以及新请求较晚到达的三种交错。Packed 队列允许分别发布、完成和回收，观察四槽环的 wrap、Buffer ID 与空闲额度；教学模型采用单描述符顺序完成，正文另解释乱序与多描述符链。HLT 的 perf 片段用于观察宿主调度，CPR 的 QMP 片段用于测试双进程交接；二者均不代表本站实测数据，不由网页执行。
vhost 演示切换后端，分别显示初始化控制、队列通知、报文数据与完成通知；Dirty Ring 演示允许逐页写入、收割和重置，检查重新保护与迁移读取的先后关系。
VFIO 演示显示映射请求字段与硬件页表关系，缺失或只读映射下的非法 DMA 不产生成功完成；后拷贝演示区分缺页事件、请求、页面安装和线程唤醒。
新增文章使用正式机制名称作为标题，版本信息放在开篇。先说明要解决的问题和解决思路，再用同一小例子串起架构、关键结构与源码过程，最后说明收益、代价、评价指标及演进方向，避免对话式说明和未经实测的性能结论。目录标题应能说明文章的实际内容，避免连续使用“基本原理”“关键源码”等泛称。
基础导读需要先解释读者必须理解的概念，不能从实现术语或调用链直接开始。用同一例子回答“问题是什么、最直接的办法为何不够、改进如何生效、成本转移到哪里”，再进入源码文章。发展演变按问题和技术层次组织：例如 PIC/APIC、MSI-X、irqfd、APICv 分别涉及控制器、设备通知、内核接口和硬件交付，不应画成彼此完全替代的单线历史。图中的地址、队列和状态应与正文例子一致；确切年份需有原始文档或提交依据。

各专题的入口文章均需单独审阅正文，不能以章节齐全或测试通过代替内容审查。组件介绍用 KVM 的设备读取、QEMU 的 4 KiB 磁盘读取、Libvirt 的暂停与恢复贯穿分层；操作介绍解释状态如何建立和交接，区分命令受理、操作完成与业务就绪。审阅时确认：基本概念先于结构名，例子能从输入走到结果，演进写明收益和剩余代价，图与正文一致，最终有评价方法和继续阅读路径。不得仅添加引言就标记为完整重写。文章开头统一显示“本文由 OpenAI Codex (GPT-6-Astra) 辅助编写。”。
`article_outline.py` 在服务端生成正文与目录的统一编号：一级“一、二、三”；同一章节有多个子标题时使用“1. 2. 3.”，只有一个时不加序号。保留旧 section 和子标题锚点；交互组件内部的标题不进入目录，也不计入编号数量。`sections` 的顺序和名称必须与正文一致，重复锚点或元数据不匹配会阻止渲染；关闭 JavaScript 时编号和目录仍可使用。纯排版不要改动已有锚点。

普通长文在宽度不超过 960px 时将目录默认收起，按钮支持键盘展开；桌面侧栏和无 JavaScript 页面继续显示完整目录。网络演示可勾选“切换时对齐阶段”，按同一 TX/RX 方向的阶段 ID 切换到另一后端的对应阶段起点；通知、轮询和硬件门铃保留各自标题及步骤。方向变化或没有对应阶段时回到初始状态，不按步骤序号硬对齐。该选项保存在演示链接的 `align=phase` 参数中。
每篇需展示解释机制所必需的数据结构：关键字段、读写角色、对象关联与操作前后的变化，并区分本地对象和线格式、地址与数据、共享状态和私有游标。结构表与交互应使用一致的示例值；已有文章也按这一要求检查。
更新后运行 `pytest`；安装 Node 时会同时执行交互模型测试，也可单独运行：

```bash
node --test tests/test_*.cjs
```
仅导出原理页面及其资源，不重建历史报告：

```bash
.venv/bin/python -c 'from virt_report.config import load_config; from virt_report.render.render import render_mechanisms; render_mechanisms(load_config())'
```

完整 `index` 导出会一并包含原理页面。动态服务只读取已审核内容，不访问源码仓库或在线分析。

原理总览的标题使用主题名称，专题标题点明设备、接口或操作。正文直接描述执行方、状态变化和观测结果。论文与会议解读写明测量条件、比较基线和结果，例如“六通道的中位数为 1130 ms，二十通道为 1310 ms”。社区动态分别记录提交、关闭、修复合入和版本发布，使用上游已有记录对应的状态。

Mermaid 图源保存在 `virt_report/content/diagrams/*.mmd`，已生成的 SVG 随项目分发，
访问页面不加载外部 CDN，也不需要 Node。修改图源时使用 Mermaid CLI 11.12.0 运行
`.venv/bin/python scripts/render_mechanism_diagrams.py`，再导出原理页面。
脚本支持 `--mmdc` 指定工具路径、`--puppeteer-config` 指定本地浏览器，以及 `--diagram 图名` 仅重建指定图；这些只是编辑工具，不是部署依赖。生成时检查可访问性说明与本地资源约束，并保存固有尺寸供缩放使用；渲染或校验失败不会覆盖原图。
正文中的图表完整等比显示，点击“放大查看”后默认适应窗口，可切换适应宽度、100% 或逐级缩放；退出后回到原阅读位置。无 JavaScript 时仍能阅读图片、图源及打开原图。
对象关联用结构图，跨线程协作用时序图，操作边界用流程图或状态表；不要求每篇都有动画。图表应补充文字难以直观表达的关系，沿用正文中的地址、字段与示例，不重复堆叠同一流程。每份 `.mmd` 需要 `accTitle` 和 `accDescr`，并登记到 `MECHANISM_DIAGRAM_NAMES`；交互演示继续负责可操作的状态变化。

## 会议内容维护

```bash
# 核对配置过的官方录用名单，不等待 DBLP 收录；不调用模型、不自动发布
.venv/bin/virt-report conference-check --year 2026
# 也可限定来源，重复检查会列出相较上次新增的标题
.venv/bin/virt-report conference-check --venue sosp --year 2026

# 更新 KVM Forum 标题并生成年度主题分析
.venv/bin/virt-report kvm-forum

# 复用已保存的 KVM Forum 标题
.venv/bin/virt-report kvm-forum --no-fetch

# 拉取学术会议目录并列出待人工复核候选
.venv/bin/virt-report conference-catalog \
  --from-year 2010 --to-year 2026 --list-candidates

# DBLP 限流时按会议续跑
.venv/bin/virt-report conference-catalog \
  --venue vee --from-year 2010 --to-year 2026

# 按会议和年份检查目录覆盖，输出仅供维护者查漏
.venv/bin/virt-report conference-catalog --no-fetch \
  --venue osdi --from-year 2010 --to-year 2025 --coverage

# 分批补查公开摘要；包括标题未命中关键词的记录
.venv/bin/virt-report conference-catalog --no-fetch \
  --venue osdi --from-year 2010 --to-year 2025 \
  --enrich-abstracts --abstract-limit 20 --list-candidates
# 补充已核验单位，并同步已收录论文的公开元数据
.venv/bin/virt-report conference-catalog --no-fetch \
  --enrich-affiliations --sync-public-metadata

# 缺少 DOI 时执行严格标题匹配；此操作较慢
.venv/bin/virt-report conference-catalog --no-fetch \
  --discover-dois --enrich-affiliations --sync-public-metadata
```

学术会议条目需要人工复核后才能进入公开内容；目录采集不下载论文全文，人工写作与校核时可按需阅读原论文。公开主链接优先采用出版方、会议官方页或已核实的 DOI；DBLP 记录用于目录溯源，有 DOI 时不再将聚合页作为主链接。历史覆盖年份只说明选录范围，不代表每一届均已导入或全部论文已收录。

主导航使用“会议”，直接打开 `conferences.html`。会议目录提供 KVM Forum、学术会议技术演进与“查看相关论文”入口；论文列表和会议子页均可返回会议目录。论文默认按发表年份从新到旧排列，也可选择“最早优先”；`sort=oldest` 与筛选、分页和论文锚点兼容。经典论文条目展示内容、点评和原文链接，原文阅读位置及关联文章保留在编辑数据中。通用内核论文可直接列在 Linux 原理章节的参考资料中。进入论文目录，需要能指出原作研究了哪一段虚拟化机制。

`--coverage` 区分目录抓取状态、已存标题、已收录、未审核、关键词候选和缺摘要数；只导入了精选论文的年份仍标记为未检查目录。未举办、目录尚未发布、未抓取和人工审核后无相关论文，不能仅凭公开数量为零相互替代。OLS 与 OSR 的经典条目依据原始出版物人工补入，尚未配置全量目录采集。

`--abstract-limit` 限制检查记录数，失败和无摘要也占用名额。优先检查尚未尝试的旧年份，逐条保存状态；无结果或出错的记录七天后可重试，重复执行能推进后续批次。范围受 `--from-year`、`--to-year`、`--venue` 限制。Crossref 返回的 DOI 和标题（包含独立副标题）须匹配；摘要仅进入本地待审目录，不自动发布。历史回补以机制覆盖和正式来源为准，不按年度数量配额凑论文。
`conference-check` 的来源在 `virt_report/content/conferences.json` 的 `edition_checks` 中配置，
核对报告保存在数据库同目录的 `conference-checks.json`（默认 `data/`，不提交）。
首次检查列出全部标题作为基线，后续列出新增标题和仍未收录的匹配候选；来源出错时保留上次成功数据并返回失败状态。
它不修改公开的“核对时间”，也不删除消失的论文。建议会议公布结果期间手动或按月执行；默认调度器不新增网络任务。

候选识别覆盖 KVM、QEMU、SEV-SNP、TDX 等技术名，并可参考目录中已有的公开摘要。
命中只是人工复核线索，不能把摘要背景中提到的技术自动视为研究对象。
DBLP 全量目录继续保存在 SQLite；官方名单检查作为提前发现新论文的补充，两者都不自动发布。
编辑完成后更新论文、年度点评及对应 `edition_checks` 的日期和说明，再运行 `index` 导出静态快照。
只有标题的已录用论文留在候选目录，筛选记录使用 `defer`，不能进入公开论文列表，也不能推断机制、架构或性能数字。获得摘要、作者项目或原文依据后再审准入；录用或发表本身不替代相关性筛选。
新增条目记录 `evidence_source_url`、`evidence_level` 和核验日期；旧记录缺少证据等级时保持 `unspecified`，不补写虚假的复核日期。可选 `pdf_url`、`code_url` 作为标题旁的 PDF、代码标签展示；证据等级、作者项目和 Artifact 来源留在编辑元数据，不另占资源行。实际复现时，另行记录环境、步骤与结果。

KVM Forum 的年度编辑内容放在 `virt_report/content/kvm_forum/YYYY.json`，精选正文放在同目录的 `YYYY.md`。总览 `kvm-forum.html` 在页面介绍之后、所有年份之前完整展示趋势总结；年度精选另导出 `kvm-forum/YYYY.html`，各演讲使用稳定锚点。2010—2026 年共 17 届已完成 95 篇解读，每年 5—7 篇。年度标题直接链接精选页，年份下方提供“原始议程”；精选入口以桌面两列、窄屏一列展示标题与实质性摘要，不使用编号列表。

每年精选 **5—10 场**，优先选择有影响力、机制创新或具体工程价值的工作，原始资料完整是写作前提。写作前需读完官方原始讲稿（PDF；官方仅提供 PPTX 时使用 PPTX），核对图表、实验条件与实现状态。每篇围绕问题与工程价值、实现挑战、解决方案、验证结果、局限与后续工作展开，区分作者证据与本站评价。`review.talks` 保存原始议题标题、作者、讲稿链接、格式及供编辑核对的页码；页码不对外展示。只有摘要或标题的候选不能充作深度解读；不能为了达到数量而虚构原文依据。

年度正文沿用受限 Markdown 渲染与右侧目录，不使用原理文章的软件基线声明。开头为 `## 本届观察 {#preface}`，每场演讲用 `## 标题 {#稳定ID}`，其后的 `component talk-source-稳定ID` 围栏生成统一来源区：原始标题后紧接讲稿下载链接，作者另起一行；窄屏自然换行，不把下载链接推向页面右侧。原始英文标题集中在这里展示。发布前检查标题与议程、正文与页码对应，并核对实验数字及 PoC／RFC 状态。网页不内嵌整份第三方讲稿。使用直接的陈述，避免设问、空泛的转折句与重复的写作说明，并检查 Markdown 标记没有泄漏到正文。

`kvm-forum` 命令仍用于历史标题和辅助分析，会调用配置中的模型，不会覆盖年度编辑稿。长期趋势单独维护在 `virt_report/content/kvm_forum_trends.json`，加载时优先于标题分析，避免旧范围的辅助分析覆盖 2026 年趋势。查看和导出页面不联网、不调用模型。会议进度根据举办地时区和起止日期计算，解读是否完成则只取决于显式的 `review` 内容，两者独立。不会因会议结束就自动生成或宣称完成解读。

仅更新会议页面可执行以下离线导出，不触发报告重建：

```bash
.venv/bin/python - <<'PY'
from virt_report import conferences, kvm_forum
from virt_report.config import Config
from virt_report.render import render
config = Config()
render.render_kvm_forum(config, *kvm_forum.load_content())
render.render_conferences(config, conferences.load_content())
PY
.venv/bin/python -m pytest tests/test_kvm_forum_reviews.py -q
# 在另一个终端启动静态预览后检查目录、来源、表格和移动端；仅访问本机。
.venv/bin/python scripts/preview_site.py --port 8092
node scripts/check_kvm_forum_browser.cjs http://127.0.0.1:8092
```

年度页面检查也包含在可选的 `npm run test:browser:review` 中，不增加日常 smoke 的页面遍历量。

论文页支持中英文关键词、单位与主题标签筛选，并与会议、年份、分页组合使用；URL 保留筛选状态。
专题的相关研究由 `topic_links` 手动精选，每类最多三篇，不参与社区条目数量或排序；版本链接只是同主题参考，不表示论文已落地。

## 版本时间线

```bash
# 核对官方发布记录，默认仅更新 data/ 中的版本快照
.venv/bin/virt-report versions-refresh --from-year 2003
# 使用离线数据显式导出 site/versions.html，不影响其他页面
.venv/bin/virt-report versions-refresh --no-fetch --export
# 维护者审核后更新仓库内公开基线，不重新联网
.venv/bin/virt-report versions-refresh --no-fetch --update-bundled
```

从主导航「版本」进入版本时间线。
默认精简视图按年展示 QEMU 的功能版本，不只保留整数大版本；项目顺序为 QEMU、KVM、Libvirt、Virtio、DPDK、SPDK，也可选择全部项目。
年份仅列出当前项目及主题有记录的年份；切换筛选时，仍有记录的年份保留，无记录的年份自动回到“全部年份”。
“主题”依次提供设备直通 / VFIO、虚拟 I/O / virtio、热迁移筛选，仅在 QEMU、KVM、Libvirt 和全部项目下显示，可与年份和详细视图分页组合。切换到 Virtio、DPDK 或 SPDK 时清空旧主题条件并隐藏控件及主题说明，旧 URL 中的不适用主题也会被清除。
选择“全部项目”可跨项目查看技术演变，例如
`versions.html?project=all&topic=vfio&view=detailed`。切换主题回到第一页；
版本直达链接会清除阻挡该版本显示的筛选并展开对应年份。
热迁移使用 `topic=migration`，涵盖数据传输、收敛、设备状态和兼容性改进，
不因提到迁移就纳入普通存储镜像、尚未支持的能力或 QEMU 在线升级。
各年份默认展开，精简视图可点击年份收起或展开；切换筛选或视图时重新展开，版本直达链接也会展开对应年份。
详细视图提供发布要点、来源链接及官方提供的提交数、贡献者数，支持
10／20／30 条分页，数量按功能版本计。两种视图均不列出维护补丁及 RC，
页面底部提供官方完整版本记录入口。KVM 按 Linux 版本标注；旧编号按各项目历史规则识别。
已采集的维护版本仍保留在离线数据中，不因页面精简而删除。

Virtio 单独按规范文档展示，从可核验的 0.8.7、0.9.5 草案到 OASIS 1.x；草案与委员会规范分别标注，不能将最早收录日期视为协议诞生日期。详细视图提供各版核心要点、原始文档与 PDF，规范版本与实现软件版本分开理解。
DPDK、SPDK 按各自官方发布记录跟踪软件版本；vhost-user 不作为版本项目，其邮件采集与原理文章保持不变。

报告归档、论文、专题、搜索与版本详细视图使用同一分页组件。
改变筛选或每页数量回到第一页，翻页滚动到列表开头；URL 保留筛选和分页参数。

采集结果位于 `data/versions.json`，小型 HTTP 缓存位于 `data/versions/http/`。
`virt_report/content/versions.json` 提供可直接预览的公开基线；
`version_notes.json` 保存根据官方材料人工整理的中文要点。后续尚未整理的要点
保留官方原文或发布链接，不调用 AI 推断特性是否落入某个版本。
中文说明优先于自动提取的原文，采集刷新不会覆盖人工内容。每个版本以 2—4 条
实质变化为主，区分初步支持、正式支持和默认启用；KVM 仅归纳相关子系统变化。
历史补充可引用官方 Wiki、合并记录或发布标签下的历史文档，使用 `source_url`
记录要点依据，不改变版本本身的发布日期来源。缺少可靠依据时明确保留内容缺口。
`version_topics.json` 人工维护主题与版本的对应关系，只关联有中文要点及依据的功能版本，
不按关键词自动扩展，不将 VFIO 或 virtio 虚构为独立软件版本。增加成员后运行版本测试；
如需同时展示两个主题，可把同一版本加入两个列表，网页不会重复计数。
安装 Playwright 与 Chromium 后，可在静态预览运行期间执行
`node scripts/check_versions_browser.cjs http://127.0.0.1:8091/versions.html`，
检查组合筛选、分页、直达链接与移动端宽度；`PLAYWRIGHT_MODULE` 可指定已有安装路径。
网页只读快照；来源失败保留原记录，独立刷新不会重建全站。
默认 `schedule.auto_export: false` 时，定时刷新不写入 Git 跟踪的 `site/`；
启用 `auto_export` 或显式传入 `--export` 才导出版本页，`index` 仍可导出完整站点。
检查时间以 UTC 保存、按站点时区显示；官方发布日期保持原样。

## 论文准入与精选维护

论文页标题为“论文”，介绍分别显示论文、专著和经典数量。筛选栏右侧提供等宽的“经典”“综述”按钮，默认均未选中，显示全部；点击高亮并互斥切换，再次点击当前按钮恢复全部。“综述”包含 `publication_type` 为 `survey` 和 `monograph` 的条目。介绍与搜索框间距为 16px。标题行不再提供“会议 →”链接，顶部主导航保留“会议”；会议目录分学术会议与 KVM Forum。准入围绕 VMM / Hypervisor、真实 ISA 模拟、Guest/Host 资源与设备接口、VM 状态交接及其隔离安全；专题综述与教程型专著另行审核覆盖范围。仅使用虚机的云应用、泛控制面调度、进程沙箱或只有标题依据的条目不进入公开目录。

各目录页不再重复显示英文 eyebrow，会议目录也不显示标题上方的“论文”面包屑，论文列表入口使用“查看相关论文”。学术会议时间线保留按年份查看论文的链接，页首不再重复会议目录和总表入口。文章与专题的分类面包屑、报告的类型和日期继续保留。版本栏直接显示各项目，保留可访问性名称，不再显示“最新版本 / 规范”标签。

- `content/conferences.json`（位于 `virt_report/` 下）只保存正式收录条目，保留稳定 id；相关性不足的条目应从这里移除，同时清理年度综述、专题引用和单位覆盖记录。
- `content/paper_screening.json` 保存每篇候选的明确决定（keep / exclude / defer）、具体理由、来源和复核范围。`review_focus` 标明这轮逐篇核对的机制，移出的条目也保留理由和原始链接。单列的教程型专著不计入论文。保留集合必须与公开目录完全一致，不能漏审新条目。`editorial_record` 只表示重新审查既有介绍和点评，不代表此次重新阅读原文；边界条目用一手材料补核。
- `content/paper_readings.json` 单独维护精选。至少满足奠基机制、代表性设计或工程价值之一，另写问题、机制、实验条件、优点、局限和今天的适用边界。年度示例、发表状态、引用量和会议级别不自动授予精选。
- 原文只链接，不把下载的 PDF、全文转录或原始摘要提交到站点。明确记录阅读过的段落；未复现实验就不称为验证性能。无法获取完整 PDF 时，披露所依据的一手摘录或作者说明，不能补造实验数字。

[SOSP 2025/2026 目录复核](sosp-paper-audit.md)列出两届名单中实际补上的论文、同批恢复的 ATC 论文，以及容易混淆但未收录的边界例子。

页面通过 `?scope=curated` 和 `?scope=surveys` 分别保留经典、综述与专著筛选，默认全部范围省略 scope；旧 `?scope=all`、筛选参数和论文锚点仍兼容。默认按年份倒序，也可选择最早优先。年份、来源菜单显示当前条件下的数量，只保留有结果的选项；数量忽略该下拉框自己的选中值，计入其余筛选条件。改变范围或关键词后，不再有效的年份／来源选择会被清除。“清除筛选”重置年份、来源、关键词和主题，保留当前快捷筛选；再次点击高亮按钮可恢复全部。搜索无结果时保留选定范围；直达论文锚点时，仅在当前范围不包含目标条目时恢复全部。按钮使用 `aria-pressed`，支持键盘、刷新及浏览器前进后退。无 JavaScript 时全部文献按年份倒序直接可读。

公开条目保留内容与点评，PDF 和代码链接放在标题旁；不展示入选说明、阅读指南折叠区、逐篇核对页脚或证据等级标记。完整阅读记录仍保存在 `paper_readings.json` 供编辑复核，有限原文获取的实质性限制仍应如实披露。

写点评时先说作者发现了什么，再说明谁做了什么、代价落在哪儿。用两三句短话讲清一个问题。比如写快照恢复，可以说「页已经在内存里，vCPU 还要等地址映射建好才能访问」。遇到难懂的概念，用一个读者熟悉的例子。删掉设问、「值得一提」和空泛的阅读建议。保留影响结论的实验条件、比较对象和数字；只有摘要依据就按摘要的范围写。普通条目改 `commentary`，经典条目的页面点评来自 `paper_readings.json` 中的 `evaluation`、`strengths`、`limitations`。

阅读组织参考 [Amanda Stent 的论文阅读指南](https://www.cs.cmu.edu/~15712/papers/howtoreadacspaper.pdf)：问题、方法、证据和结论分开；中文点评须独立撰写，不复刻其他项目的文章。更新后运行论文测试、浏览器检查并重新导出 `site/`。`npm run test:browser` 快速检查经典／综述筛选、URL 恢复与文章交互；`npm run test:browser:review` 额外检查紧凑间距、旧链接定位、无脚本阅读，以及六篇 Linux 文章的多尺寸布局和每张图的查看器。

“Linux 基础”位于原理目录末尾。“Linux 内核”主题链接 `linux-kernel-evolution.html`，从一次文件读取说明用户态、内核态、调度、内存与 I/O 的分工，并介绍 Linux 的演进。六篇专文分别讲系统启动、进程与调度、内存、中断、存储 I/O 和网络 I/O。COW 图展示写入前后两个进程各自指向哪一页；缺页对照表给出内核处理条件和应用可见结果。图源与离线 SVG 一起维护，历史与当前实现分别引用对应版本。

## 备份与恢复

```bash
# 创建一致性的 gzip 快照并输出 SHA-256
.venv/bin/virt-report backup data/backups/virt-report.db.gz

# 创建自动快照，成功后只保留这一份（日期改为当天）
.venv/bin/virt-report backup data/backups/auto-2026-09-20.db.gz --keep-count 1

# 停止 Web 和调度器后恢复；原数据库会先自动备份
.venv/bin/virt-report restore data/backups/virt-report.db.gz \
  --sha256 <摘要> --force
```

不要直接复制正在写入的 SQLite 文件。默认每天自动备份，仅保留最新一份已校验快照；
手工备份不参与自动清理。`--keep-days` 仍可用于旧的按天保留方式，不能与 `--keep-count` 同用。
生产部署的完整操作见[部署与运维](DEPLOYMENT.md)。

## 开发检查

```bash
.venv/bin/python -m pytest tests/ -q
.venv/bin/python -m pyflakes virt_report tests
```

模型测试直接使用 Node 内置测试运行器，无须安装 npm 依赖或浏览器。浏览器检查使用锁定的 Playwright 版本，只访问本机静态站点，不采集社区数据，不调用模型，也不读取真实数据库或 `.env`。

```bash
npm run test:models
# 本地首次使用浏览器检查时安装；仅下载无头浏览器
npm ci
npx playwright install --with-deps --only-shell chromium
# 日常快速检查，桌面与手机两个宽度；成功时不生成截图
npm run test:browser
# 按需运行原有 11 组多尺寸审查
npm run test:browser:review
# 全场景、视图与宽度审查，额外包含全局布局检查（较慢）
npm run test:browser:full
```

入口脚本自动选择本机端口、启动静态预览并在结束时关闭自己的服务。默认快速检查论文快捷筛选与分页、版本联动筛选、搜索与直达链接、文章目录与图形查看器、磁盘/网络单步操作，以及 Split / Packed 队列切换；只用 1440px 和 390px 两种尺寸，并保留无脚本阅读检查。各场景逐步状态由模型测试验证，多尺寸穷举与成功截图留给 `review` / `full`。快速检查的子进程上限为 3 分钟，失败保留截图、trace 和错误信息，不自动重试掩盖断言失败。

`BROWSER_ARTIFACT_DIR` 可指定日志目录（默认 `/tmp/virt-report-browser`），不同模式分别写入 `smoke/`、`review/`、`full/`，并记录各组耗时 `timings.json`。`VIRT_REPORT_PYTHON` 可指定 Python 解释器，`PLAYWRIGHT_MODULE` 可指定 Playwright 安装位置。已安装 Chrome 的环境可使用 `PLAYWRIGHT_CHANNEL=chrome npm run test:browser`，免去额外下载 Chromium；不设置时使用 Playwright 自带的无头 Chromium。

GitHub Actions 的常规 `CI` 独立运行 Python 测试、容器构建与纯 Node 模型测试。`Browser checks` 只在页面、静态资源、内容目录或浏览器脚本相关改动时自动运行快速检查；文档、采集和摘要代码的单独修改不触发浏览器。它固定使用 `ubuntu-24.04` 与 runner 预装 Chrome，无须每次执行 apt、下载浏览器或安装 Python 项目依赖。日常 job 上限为 6 分钟，仅失败时上传诊断文件。需要完整审查时，在 Actions 的 `Browser checks` 中手动运行并勾选 `full`，上限为 25 分钟，保留截图 7 天。新提交会取消同分支过时的检查。

浏览器检查验证的是网站交互；演示机制仍以源码、规范与模型测试为依据，实机行为需单独进行 QEMU/KVM 实验。
