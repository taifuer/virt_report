# 部署与运维

[本机使用](USAGE.md) · [更新部署](#更新部署) · [备份与恢复](#备份与恢复)

## 首次启动

在 Linux 上使用 Docker Compose。`web` 从 SQLite 渲染页面，`scheduler` 执行采集、生成、备份等任务。两者共享宿主机的 `data/` 和 `site/`。默认端口为 `127.0.0.1:8090`，对外服务使用 HTTPS 反向代理。

```bash
git clone https://github.com/taifuer/virt_report.git
cd virt_report
cp -n .env.example .env
```

在 `.env` 中配置 `DEEPSEEK_API_KEY` 和随机长密钥 `METRICS_ACCESS_KEY`。`GITLAB_TOKEN` 可选。根据网络环境设置 `PYTHON_IMAGE`、`DEBIAN_MIRROR`、`PIP_INDEX_URL`。在 `config.yaml` 中设置本站的 `render.site_url`，并确认下方的调度和费用选项。配置文件随镜像构建，修改后需重新构建。

```bash
docker compose build web scheduler
```

**迁移已有站点**：按[恢复步骤](#备份与恢复)导入数据。**新站点**：先采集并核对覆盖，再生成首份日报。首次下载整月 mbox 和 Git 历史可能耗时较长。

```bash
docker compose run --rm scheduler virt-report --config /app/config.yaml fetch --since-days 4
docker compose run --rm scheduler virt-report --config /app/config.yaml status
docker compose run --rm scheduler virt-report --config /app/config.yaml daily --no-fetch --require-ai --wait-for-coverage
docker compose up -d --wait web scheduler
docker compose ps
```

首轮覆盖不足时，按[退出码](USAGE.md#采集与回填)补采。`site/` 中随源码分发的历史快照不会自动导入 SQLite。

## 默认调度

| 任务 | 默认时间 | 结果 |
| --- | --- | --- |
| 增量采集 | 每 4 小时的第 7 分钟 | 更新最近 4 天的活动及索引 |
| 日报 | 每天 00:15 | 前一自然日 |
| 社区周报 | 周一 00:25 | 上一个 ISO 周 |
| 月报 | 每月 1 日 00:35 | 上一自然月 |
| 数据库备份 | 每天 01:05 | 保留最新一份通过校验的自动备份 |
| 业界周报 | 周一 02:00，北京时间 | 自动采编上一周的产品与技术动态，更新栏目和 RSS |
| 版本记录 | 每天 03:35 | 刷新运行快照 |

除业界任务固定为北京时间外，调度使用项目时区，默认 `Asia/Shanghai`。首次启动检查当前分钟，重启时最多回看 24 小时。每项任务默认超时 1 小时，含首轮最多运行 3 次，间隔 15 分钟。已发布的社区报告跳过自动重编。宿主机选择 `scripts/run_*.sh` 时，停用 Compose 调度器，避免重复采集和调用。

### 自动发布与费用

- 社区报告复用采集结果，启用 `--no-fetch --require-ai`。关键来源有已知缺口时前两轮等待补齐，最后一次允许附覆盖提示发布。详见[发布规则](REPORTING.md#ai-点评与发布)。
- 业界周报默认同时启用模型撰稿和网页检索。只关闭付费检索：在 `schedule` 中设 `industry_web_search: false`。仅采集固定来源并留存草稿：设置 `industry_auto_publish: false` 和 `industry_draft_ai: false`。完全关闭该任务：`industry_cron: ""`。
- `auto_export` 默认关闭。动态服务可直接读取新报告；业界任务会独立更新相关页面。纯静态站点可启用全站导出。

## 更新部署

升级前先执行下一节的备份，确认没有采编任务运行。保存本地部署差异，使用快进更新；遇到冲突时先核对配置。下面是从旧版本升级并重建专题、搜索索引的步骤：

```bash
git pull --ff-only
docker compose build web scheduler
docker compose stop scheduler web
docker compose run --rm web virt-report --config /app/config.yaml topics-refresh
docker compose run --rm web virt-report --config /app/config.yaml search-refresh
docker compose up -d --wait web scheduler
docker compose ps
curl -fsS http://127.0.0.1:8090/healthz
curl -fsS http://127.0.0.1:8090/readyz
```

新版本首次打开数据库时自动更新表结构。重建派生索引使用已存数据，保留历史报告正文，不调用模型。检查失败时查看 `docker compose logs --tail=100 web scheduler`，保留备份用于恢复。

## 备份与恢复

数据库使用 SQLite WAL，运行中通过内置备份命令生成一致性快照。保存输出的文件名和 SHA-256，并把备份复制到独立存储：

```bash
docker compose exec scheduler virt-report --config /app/config.yaml backup
```

`schedule.backup_keep_count` 控制 `data/backups/auto-YYYY-MM-DD.db.gz` 的保留数量，手动快照单独管理。**数据库快照不含业界稿件。** 另行备份 `data/industry/published/`，如需继续采编，保留 `data/industry/drafts/`。自行维护的版本快照在 `data/versions.json`。运行数据、配置密钥和备份均应存于仓库外的私有备份位置。

恢复时先停止服务，将快照放入 `data/backups/` 并还原独立保存的目录。将下面的文件名和摘要替换为实际值。`--force` 会替换当前数据库，已有数据库会先备份。

```bash
docker compose stop web scheduler
docker compose run --rm web virt-report --config /app/config.yaml restore \
  /app/data/backups/virt-report.db.gz --sha256 "替换为备份摘要" --force
docker compose up -d --wait web scheduler
```

## 反向代理与健康检查

| 路径 | 用途 |
| --- | --- |
| `/healthz` | 检查 Web 与 SQLite 是否可访问 |
| `/readyz` | 检查来源新鲜度和应刊报告；就绪时为 200，异常时为 503 |
| `/metrics.html` | 管理员直接访问的运行状态页，公共页脚不展示入口 |
| `/api/metrics`、`/api/status` | 使用 Bearer 凭证读取运行指标和详细状态 |

必要来源或 GitLab 超过 12 小时未完整采集时，先检查采集记录；`required: false` 的补充邮件源可单独排查。状态页和管理 API 由 `METRICS_ACCESS_KEY` 保护，响应为 `private, no-store`。登录会话默认有效 12 小时，失败尝试按直接连接地址限流。代理应保留应用安全响应头，禁用管理路径的共享缓存，按需在入口按客户端地址限流。

社区 RSS 使用 `/feed.xml`、`/daily/feed.xml`、`/weekly/feed.xml` 和 `/monthly/feed.xml`，业界使用 `/industry/feed.xml`。配置公开地址后提供 `/robots.txt` 和 `/sitemap.xml`。静态导出不含管理页面。
