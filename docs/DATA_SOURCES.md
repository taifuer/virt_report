# 数据来源与采集

## 社区数据源

| 来源 | 采集方式 | 主要内容 |
|---|---|---|
| [qemu-devel](https://lists.gnu.org/archive/mbox/qemu-devel/) | GNU 月度 mbox + HTTP Range 增量 | QEMU 补丁、RFC 与评审讨论 |
| [KVM](https://lore.kernel.org/kvm/) | lore/public-inbox Git epoch | KVM 内核补丁与邮件线程 |
| [libvirt-devel](https://lists.libvirt.org/archives/list/devel@lists.libvirt.org/) | 官方 HyperKitty 归档与 REST API | libvirt 补丁和社区讨论 |
| [QEMU GitLab](https://gitlab.com/qemu-project/qemu) | GitLab API v4 | Issue；项目不接受 GitLab MR |
| [libvirt GitLab](https://gitlab.com/libvirt/libvirt) | GitLab API v4 | Issue 与 Merge Request |
| [virtio-dev](https://lore.kernel.org/virtio-dev/) | lore/public-inbox Git | Virtio 协议与实现讨论；补充源 |
| [virtio-comment](https://lore.kernel.org/virtio-comment/) | lore/public-inbox Git | Virtio 规范意见与评审；补充源 |
| [vhost-user](https://lore.kernel.org/vhost-user/) | lore/public-inbox Git | vhost-user 协议及后端协作；补充源 |

邮件列表和 GitLab 项目由 [config.yaml](../config.yaml) 的 `sources` 管理。三个补充列表从 `2026-11-05` 开始采集，`required: false` 表示失败时单独记录，不阻塞主来源就绪检查。各周期如何使用这些来源，见[项目与来源范围](REPORTING.md#项目与来源范围)。

### 增量策略

- **qemu-devel**：按月缓存到 `data/mbox/`。再次请求时用 64 KiB 重叠区核对文件尾部，匹配后追加新增字节，校验失败再下载整月。
- **KVM 与补充列表**：同步 public-inbox Git 归档，解析 RFC 822 邮件。KVM 日常使用 epoch 1，历史回填可读取 epoch 0 和 1。空窗口遇到浅克隆错误时，额外探测远端最新提交的时间，确认早于缓冲边界后记为空扫描。
- **libvirt-devel**：从 HyperKitty 月度归档发现线程，使用 REST API 取得 Message-ID、父邮件、作者、时间和正文。
- **GitLab**：按活动时间分页读取公开项目，保存独立的历史快照。QEMU 采集 Issue；libvirt 同时采集 Issue 和 MR。

原始活动以 `(source, project, native_id)` 去重。`activity_at` 使用发信时间或 GitLab 最近活动时间，统一写为 UTC。讨论按邮件头的回复关系重建，送入模型的片段保留相关修订、条件与撤销说明。重编历史报告时，GitLab 的新状态不会回填到旧周期。

### 覆盖与重试

`fetch_runs` 保存结果与错误；`collection_batches`、`collection_scans` 保存请求范围和每个来源的扫描结果。用已完整扫描的区间并集判断覆盖，分别记录完整、部分完整和未知。一次完整的空扫描与采集失败有不同含义。

同批次重试会跳过已完成来源，保留未完成的起点并逐步增加分页预算。自动回补向前最多查找 30 天，更早的缺口可[手工回填](USAGE.md#采集与回填)。

## 业界与产品公告

[固定来源](../virt_report/industry_watch.py)包括国内外云厂商产品公告、官方博客、RSS、计算服务发布记录、Intel TDX 与 AMD MxGPU 项目发布页、NVIDIA vGPU 订阅等。

海外直连渠道包括 AWS 公告与计算博客、Azure 技术社区与 [Azure Updates](https://www.microsoft.com/releasecommunications/api/v2/azure/rss)、[Compute Engine 发布记录](https://docs.cloud.google.com/compute/docs/release-notes)以及 [Oracle Cloud Compute 订阅](https://docs.oracle.com/en-us/iaas/releasenotes/services/compute/feed)。Google 主站不可用或未返回日期标题时，改读官方区域站。Azure Updates 以独立公告 ID、订阅摘要和发布日期为准，不从通用页面提取正文。

[定向检索](../virt_report/industry_discovery.py)另查阿里云、腾讯云、华为云、火山引擎、AWS、Azure 和 Google Cloud 的官方域名和路径。每次采集最多调用 21 次 [DeepSeek Search](https://api-docs.deepseek.com/zh-cn/guides/search/)，每次最多 10 条结果。先按页面归并，再为缺少正文或日期依据的材料限量调用 Fetch（每家最多 2 次，合计最多 14 次，含日期复核与备用抓取）。同页独立发布按各自的日期和小节处理。搜索摘要和索引时间不作证据。

## 版本与规范

| 对象 | 发布依据 |
| --- | --- |
| QEMU | 官方发布博客、GitLab 标签和早期 qemu-devel 公告 |
| KVM | Linux 正式版本标签，配合维护者合并记录整理 KVM 子系统变化 |
| libvirt | 官方发布说明和 GitLab 标签 |
| Virtio | 早期规范原文与 OASIS 文档，保留草案、委员会规范等阶段 |
| DPDK、SPDK | 各自的官方下载索引、发布说明或博客 |

时间线按项目和版本去重，页面列出功能版本与规范，维护版记录保留在离线数据中。运行快照位于 `data/versions.json`，HTTP 缓存位于 `data/versions/http/`，仓库内的公开基线由维护者审核后更新。源码文章注明其使用的版本，独立于时间线刷新。

## 会议与论文

KVM Forum 的原始议程和讲稿用于年度解读。学术会议目录从官方录用名单及 DBLP 发现候选，通过出版方、会议页面与 DOI 元数据核对标题、单位及来源。原始目录保存在本地，公开站点只展示审核后的选录。见[维护流程](USAGE.md#会议内容维护)和[数据政策](DATA_POLICY.md)。
