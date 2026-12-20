# M2 数据采集、审核与版本发布

本阶段在 M1 提交 `0b6e453` 上实现单机离线发布。来源仍为四校，验证了中大、暨大和华师三类网站。未扩校、未部署、未切换日常使用的数据库。验收指标见 [验收记录](acceptance.md)。

## 数据流与使用边界

1. `collect/sites.json` 管理学校入口与适配器。频率 frequency 默认 manual，parser_version 默认 1。采集报告保存配置、请求统计和列表成功时间。沿用 robots、限速、超时、退避与单校重跑。频率是元数据，未启动定时服务。
2. 原有 `KAOYAN_DB` 作为采集库。缓存按内容 SHA-256 命名，父子关系通过 parent_doc_id 记录。HTML 返回 304 时 full 模式仍检查已缓存页面中的附件。WebForms 专业目录只登记能确认学院、年份、全日制和页次的结果。仅凭发布日期不推算新采集公告的招生年。
3. 首次审核前保留原有路径，因此应在正式采集前建立并批准基线。bootstrap 从种子和原文重新建库，不直接发布旧库里此前积累的额外文档。旧库仍保留，资料缺失或无出处的记录要核查。不要把已投入采集的库当作空库重跑 seed。
4. 每次只审核一个来源变更。构建时复制已发布库，替换该来源事实，清理受影响的混年备注和对应缺失登记，保留独立来源。标记个人信息的材料不进入增量发布。不匹配规则的普通通知可只进检索。新版无有效事实时不能清空原有事实。新版覆盖不完整时逐条检查 before 和 after，尤其注意 after 为空的删除项。
5. 审核前后均使用独立 SQLite 和 BM25 文件。未变化的片段从已校验的旧版本复用，每版仍保留完整文件。首次批准后，查询库只读。切换记录和审核状态同一事务提交，Agent 单次运行固定在一个版本。已发布版的 SQL 与检索路径不会分别切换。服务端首次加载某版时重建内存 BM25。
6. 管理命令在本地运行，依赖操作系统权限。审核人是审计字段，不提供身份认证。版本目录位于数据库文件旁的 `<数据库名>.releases/`，内有 ledger.sqlite 和按版本号隔离的候选库及索引。目录由 Git 忽略。不要修改已发布文件，不要单独移走账本。备份需包含账本、快照、原始资料及采集缓存。失败版本和历史文件暂不自动清理。

## 操作步骤

在仓库根目录激活虚拟环境，确认 CLI 与 API 指向相同的 KAOYAN_DB、KAOYAN_DATA_DIR 和 CRAWL_CACHE_DIR。演练时建议显式设置隔离目录，所有命令在同一 shell 中运行。

```bash
work=$(mktemp -d)
export KAOYAN_DB="$work/stage.db" CRAWL_CACHE_DIR="$work/cache"
python scripts/seed_kaoyan.py --db "$KAOYAN_DB"
python scripts/release_kaoyan.py bootstrap
python scripts/release_kaoyan.py history
```

先查看候选的 id、state、report.facts 和 report.index。下文 VERSION、DOC、OLD、REVIEWER、REASON 使用实际值。审核应记录来源、字段口径和结论。批准首个版本将使指向该库的查询服务切换到快照。

```bash
python scripts/release_kaoyan.py show "$VERSION"
python scripts/release_kaoyan.py approve "$VERSION" --reviewer "$REVIEWER" --reason "$REASON"
```

采集自行选择学校与模式。以下首条命令会访问官方网站并写入演练采集库。遇到认证限制只使用获得授权的手动下载材料，同一附件版本应提供稳定的 --url。也可以先用 --dry-run 检查入口。

```bash
python scripts/crawl_kaoyan.py --school jnu --mode full --no-dry-run
python scripts/release_kaoyan.py inbox --school jnu
python scripts/release_kaoyan.py update "$DOC"
```

inbox 给出采集库和发布库的差异，重复项、已拒绝项仍需结合 history 判断。404 或 410 属于撤回信号，确认后用 `withdraw "$DOC"` 代替 update。阻断或超时不等同撤回。重复准备同一待审候选复用 ID。failed 不可批准，需要修复来源或解析规则再准备。状态为 pending 后，选择批准或拒绝其中之一。

```bash
python scripts/release_kaoyan.py show "$VERSION"
python scripts/release_kaoyan.py approve "$VERSION" --reviewer "$REVIEWER" --reason "$REASON" --accept-changes
# 如审核不通过，改用下行
python scripts/release_kaoyan.py reject "$VERSION" --reviewer "$REVIEWER" --reason "$REASON"
```

有事实差异、冲突或撤回时需要 --accept-changes。它保留其他来源，不裁决哪一方正确。如无法解释冲突，应拒绝本次发布。基线已变化的候选不能直接批准，需拒绝并重新生成。回滚只允许选择已批准且文件指纹一致的历史版本。

```bash
python scripts/release_kaoyan.py rollback "$OLD" --reviewer "$REVIEWER" --reason "$REASON"
python scripts/release_kaoyan.py history
```

## 限制

发布流程强制使用本地规则、无 OCR 和 BM25，不会调用模型。对扫描件先核对 docs_needs_ocr、docs_failed、docs_missing 和原文，不能把未索引当作没有政策。旧版独立索引脚本的向量或 OCR 配置不会自动迁移。新版本审核仅覆盖数据库与检索内容，不包括学校别名配置、解析器代码及前端。并发候选以基线版本做校验，同一账本串行写入。当前阶段没有远程审批、自动放行、订阅推送或跨机器事务。
