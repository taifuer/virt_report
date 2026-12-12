# virt-report

追踪 QEMU、KVM、libvirt 与 Virtio 的中文技术简报。社区报告从邮件列表和 GitLab 中筛选影响虚拟机运行的变化，保留原始补丁、评审和问题链接。业界周报单独整理云服务、硬件和虚拟化产品的发布与部署进展。

[在线阅读](https://virt.taifua.com/) · [社区报告 RSS](https://virt.taifua.com/feed.xml) · [业界周报 RSS](https://virt.taifua.com/industry/feed.xml) · [下载发行版](https://github.com/taifuer/virt_report/releases/latest)

[![日报示例：从重点跳到原始议题，按项目、条目类型和架构筛选](demo/demo-daily.png)](https://virt.taifua.com/daily/2026-12-11.html)

<details>
<summary>首页日历与专题页截图</summary>

[![首页：按日、周、月查找历史报告](demo/demo-home.png)](https://virt.taifua.com/)
[![热迁移专题：对照上游讨论与历次报告](demo/demo-topics.png)](https://virt.taifua.com/topics.html)

</details>

## 阅读入口

- [社区报告](https://virt.taifua.com/)：日报列出当天重点，周报和月报梳理一项改动从提案、验证到合入的进展。按[专题](https://virt.taifua.com/topics.html)跟踪热迁移、热升级、性能和故障修复。
- [业界周报](https://virt.taifua.com/industry/)：每周一汇总上周的产品变化，附官方来源。[业界概览](https://virt.taifua.com/industry/overview.html)按技术层次介绍厂商、开源项目和产品。
- [虚拟化原理](https://virt.taifua.com/mechanisms.html)：对照源码和图表阅读，点击 ▷ 逐步查看地址翻译、I/O 请求和中断交付等过程。
- [版本时间线](https://virt.taifua.com/versions.html) · [KVM Forum 演讲解读](https://virt.taifua.com/kvm-forum.html) · [相关论文](https://virt.taifua.com/conference-papers.html)

## 本地预览

仓库自带可浏览的 [静态快照](site/)。在仓库根目录用 Python 3.11+ 启动预览，无需安装依赖、采集数据或配置密钥。

```bash
python3 -m venv .venv
.venv/bin/python scripts/preview_site.py
```

打开 <http://127.0.0.1:8091/>。静态版可以搜索原理文章与演示、KVM Forum 演讲、业界周报和论文；搜索已刊社区议题需要运行带 SQLite 索引的动态服务。

## 自行运行

[使用指南](docs/USAGE.md)介绍采集、生成首份报告与维护内容。[部署指南](docs/DEPLOYMENT.md)介绍 Docker Compose、自动调度、升级与备份。生成 AI 报告和启用业界网页检索会产生 API 费用。

[数据来源](docs/DATA_SOURCES.md) · [选题与发布规则](docs/REPORTING.md) · [更新日志](CHANGELOG.md)

代码采用 [Apache-2.0](LICENSE)。报告、原创内容与第三方材料的使用范围见[数据政策](docs/DATA_POLICY.md)。
