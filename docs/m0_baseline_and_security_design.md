# M0 基线与安全架构

| 交付项 | 版本 |
| --- | --- |
| 产品发布名 | opentest-V0.1 |
| 应用与 Python 包 | 0.1.0 |
| Flutter 构建 | 0.1.0+1 |
| SQLite 架构 | 1.20.0（由 `EXPECTED_SCHEMA_VERSION` 定义） |
| Windows 安装器 | 0.1.0 |
| 更新通道 | open-source |
| 最低可升级应用版本 | 0.1.0 |

## 迁移兼容矩阵

| 修订 | 前置 | 完成后的 schema | 迁移内容 |
| --- | --- | --- | --- |
| 001 | 空库 | 0.1.0 | 初始架构 |
| 002 | 001 | 1.1.0 | 导师协作与 AI 关联 |
| 003 | 002 | 0.1.0 | 通用服务与搜索 |
| 004 | 003 | 1.3.0 | 文献库 |
| 005 | 004 | 1.4.0 | 文献通用关联 |
| 006 | 005 | 1.5.0 | 财务工作区 |
| 007 | 006 | 1.6.0 | 经费范围 |
| 008 | 007 | 1.7.0 | 积分与奖励兑换 |
| 009 | 008 | 1.8.0 | 日复盘流程 |
| 010 | 009 | 1.9.0 | 科研证据工作区 |
| 011 | 010 | 1.10.0 | 个人工作台 |
| 012 | 011 | 1.12.0 | 奖励启用状态 |
| 013 | 012 | 1.13.0 | 同步架构元数据，记录基线冻结时间 |
| 014 | 013 | 1.14.0 | 增加阅读可见性、PDF 结构及翻译检查点 |
| 015 | 014 | 1.15.0 | 增加资产分类与元数据、实验追溯和提交前检查 |
| 016 | 015 | 1.16.0 | 增加生活域保险库配置与备份域标记 |

现有归档按 `migration_records` 的成功记录识别已应用修订。旧库可能已执行 012 而元数据仍为 1.10.0。这种情况依次应用 013、014 和 015，避免重复执行 012。新库从 001 顺序应用至 016。每次迁移在同一数据库事务内记录成功和架构版本，事务提交前执行数据库健康检查。

升级现有归档时先保留 SQLite 快照及所配置的托管文件，并通过 ZIP 清单、哈希和数据库健康检查验证备份。备份失败则停止升级。迁移失败时恢复升级前快照并阻止进入主界面。若恢复也失败，保留原始备份供管理员在独立目录验证和恢复。生产回退使用经验证的完整备份，013、014 和 015 的降级函数仅供测试演练。升级后核对 `PRAGMA integrity_check`、外键及版本 RPC。

## 数据分类与所有权

| 级别 | 数据域 | 所有权与访问 |
| --- | --- | --- |
| L0 生活隐私 | life | 本人解锁后访问 |
| L1 科研私有 | research | 所有者管理和发起显式共享或提交 |
| L2 项目协作 | research | 绑定项目，按有效成员权限访问 |
| L3 导师阅读 | research | 所有者可读取和导出，指导或组织范围内的主管仅可读取不含全文或私密内容的投影 |
| L4 归档候选 | research | 提交者查看或撤回，范围内评审者查看、评审或批准归档 |
| L5 已归档 | research | 保持只读，导出或下载须验证授权和机密等级 |
| L6 安全元数据 | system | 仅范围内管理员和审计员读取安全元数据与审计摘要 |

机密等级为 `internal`（内部）、`restricted`（受限）、`confidential`（机密）。机密归档禁用下载与导出，受限和内部归档都要求有效的资源级授权。拒绝统一返回「无权访问此内容或内容不存在」。

### 显式共享状态机

L1 草稿由所有者显式共享到指定项目后成为 L2 协作内容。共享或撤销命令应原子地写入目标项目、授权范围和审计事件。L3 是范围内导师阅读的独立字段投影，排除全文、私人笔记、批注与译文。所有者显式提交时生成 L4 待审核快照，提交者可以撤回。评审拒绝需给出理由，修改后应重新提交。批准后生成 L5 只读修订。新版本从独立草稿开始。M0 策略返回动作决策，状态持久化、审计写入与导出执行由调用服务负责。

### 科研与生活域隔离

在读取业务记录前从已验证的身份与存档会话解析数据域。项目成员资格必须绑定具体项目且处于有效状态。指导范围、组织范围与授权必须针对当前资源解析。生活域访问单独校验所有者和解锁状态，生活记录排除在科研检索、投影、推荐、共享与导出之外。系统域仅提供审计所需字段。组件接收经过裁剪的字段，服务端负责在查询和序列化阶段隔离原始正文。

### 角色权限矩阵

| 角色 | L0 | L1 | L2 | L3 | L4 | L5 | L6 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| student | 本人解锁 | 本人 | 按成员权限 | 本人读取和导出 | 本人查阅/撤回 | 范围内只读，授权外发 | 拒绝 |
| advisor | 本人解锁 | 本人 | 仅限有效项目成员，按成员权限访问 | 本人读取和导出，指导或组织范围内只读投影 | 本人查阅/撤回，范围内评审/批准 | 本人、有效项目成员或持有符合机密等级的有效授权者可只读，下载和导出须符合授权及机密等级要求 | 拒绝 |
| department_head | 本人解锁 | 本人 | 仅限有效项目成员，按成员权限访问 | 本人读取和导出，指导或组织范围内只读投影 | 本人查阅/撤回，范围内评审/批准 | 本人、有效项目成员或持有符合机密等级的有效授权者可只读，下载和导出须符合授权及机密等级要求 | 拒绝 |
| admin | 本人解锁 | 拒绝 | 拒绝 | 拒绝 | 拒绝 | 拒绝 | 组织范围内元数据只读 |
| auditor | 本人解锁 | 拒绝 | 拒绝 | 拒绝 | 拒绝 | 拒绝 | 组织范围内元数据只读 |

L1 所有者可导出和下载。L2 观察者只读，贡献者可创建记录，并可更新、导出和下载自己拥有的记录。管理者可编辑、删除、共享、提交、撤销、导出和下载。L2 权限均要求有效项目成员资格。L3 所有者可读取和导出自己的资源，全文和私密标记仅限制主管的读取权限。

L5 读取要求所有者、有效项目成员或符合机密等级的授权。L5 禁止创建、更新和删除。按 PRD §2.5 第 4 项，下载和导出均要求有效的短期资源级授权（`valid_grant`），即使操作者是所有者也必须取得授权。机密归档禁止下载和导出。L4 禁止普通更新及删除。未授权动作（包括发布）默认拒绝。资产类型、中文标签、元数据提示和旧编码映射由 `domain/security_policy.py` 定义。

### PRD §4.3 规范资产类型

| 编码 | 中文标签 | 必需元数据 |
| --- | --- | --- |
| `experiment_record` | 实验/仿真记录 | `goal`, `hypothesis`, `plan`, `inputs_outputs`, `parameters`, `status`, `conclusion`, `logs` |
| `text_data` | 文本数据 | `source`, `collected_at`, `authorization`, `desensitization_level`, `encoding`, `delimiter`, `field_dictionary`, `missing_value_policy`, `unit`, `record_count` |
| `structured_table` | 表格/结构化数据 | `schema_doc`, `primary_key`, `record_count`, `quality_report` |
| `simulation_code` | 仿真源代码 | `language_version`, `dependencies`, `os_env`, `compiler`, `solver`, `io_spec`, `gpu_parallel`, `no_server_exec`, `entry_command`, `commit_sha`, `license` |
| `analysis_code` | 分析代码 | `repo_snapshot`, `commit_sha`, `dependencies`, `parameters`, `io_links` |
| `config_params` | 配置与参数 | `runtime_config`, `parameter_set`, `secrets_stripped` |
| `environment_def` | 环境定义 | `os`, `dependency_lock`, `environment_hash` |
| `model` | 模型 | `format`, `version`, `training_data_version`, `license`, `checksum_sha256` |
| `result_output` | 结果与输出 | `experiment_version_id`, `logs`, `checksum_sha256` |
| `figure` | 图表 | `editable_source`, `caption`, `paper_location` |
| `document` | 文档 | `author`, `version`, `confidentiality`, `status` |
| `achievement` | 成果 | `proof_material`, `contributors`, `project_link`, `license` |
| `external_resource` | 外部资源登记 | `source`, `version`, `license`, `fetched_at`, `snapshot_note` |
| `other` | 其他 | `classification_reason` |

## 回归检查

M0 基线参考规模为 pytest 93 项、Flutter 64 项。验收时以当次命令输出为准。

- 在项目目录设置 `PYTHONPATH=src`，使用隔离且较短的临时路径运行 `python -m pytest tests/ -v --basetemp <isolated-temp>`。
- 在 `flutter_ui` 执行 `flutter analyze --no-pub` 与 `flutter test --no-pub`。
- 核对新库、011 旧库、元数据仍为 1.10.0 的 012 旧库、预升级备份和 013/014/015 回滚演练。
- 验证 F43 版本字段、基线不一致提示和剪贴板字段白名单。检查项目 Git 差异及测试隔离路径。
