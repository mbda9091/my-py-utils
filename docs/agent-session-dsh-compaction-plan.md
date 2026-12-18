# agent-session：DSH 压缩统计方案与迭代记录（v0.2）

> 当前位置：2/5 详细方案。用户已选方案 A，要求细化，未授权实施。
>
> 状态：待实施。完成：否。更新：2026-12-18（Asia/Shanghai）。未归档。
>
> 改造前基线：`fd916a44e0708610fc35a0e212b63840809134be`。实现 commit：未实施。验收基线：尚未验收。
>
> 适用范围：从既有 DSH 会话日志统计摘要压缩，不修改 DSH。关联：[现有命令说明](../packages/agent-session/README.md)。

## 1. 结论摘要

在已有 `agent-session usage` 中新增独立的 `compactions` 对象。回答三个不同的问题：实际替换了多少历史、写入的摘要正文有多大、生成摘要的请求报告了多少 Token。前两项只汇总成功写入的样本；请求用量另计，并保留有用量但未成功落地的记录。

方案 A 不新增分词器。正文只测 Unicode 码点数和 UTF-8 字节数；输出 Token 不能当作摘要正文 Token。设计已明确接口、关联规则和验证方法。授权后先核对本机真实事件，特别是替换引用与旧版本字段，再实施；本轮没有运行功能测试。

## 2. 范围与保持项

- G1：按时间、项目查压缩尝试、成功、失败、证据不全和涉及的会话数；单会话可追溯到每次压缩。
- G2：比较不同供应商和摘要模型的正文长度、被替换历史规模及请求用量分布。即使供应商未报用量，仍可测正文。
- G3：不把压缩事件当作人类请求、普通助手回复或额外轮次；保持原 `scan`、普通用量、模型统计、效率和 Codex 行为。只读取既有日志，不输出正文或错误原文。
- 非目标：Codex 压缩、工具裁剪和图片卸载本身、摘要质量、价格、分词估算、跨单位压缩率和整体上下文降幅。下一次请求还含工具、保留历史和新增消息，不能替代摘要测量。

## 3. 现状与设计依据

| 已核对事实 | 对设计的影响 |
|---|---|
| [扫描服务](../packages/agent-session/src/agent_session/scan/service.py) 有时间条件时先探测，再按来源与会话取回候选副本；无时间条件时直接进入读取 | 扩展 `requests` 探测，不能只改最终聚合，否则窗口内只有压缩的会话会消失 |
| [事件识别](../packages/agent-session/src/agent_session/scan/messages.py) 复用 `live_records`，DSH 用量路径会跳过非助手记录；`location` 把非用户事件映射为助手 | 压缩需独立命中标记，不借用消息角色；保持继承历史剔除规则 |
| [Stream.events](../packages/agent-session/src/agent_session/usage/common.py) 向 Tracker 和普通采集器传事件；[DSH 采集器](../packages/agent-session/src/agent_session/usage/dsh.py) 按回复序列比较迁移副本 | 在两者之前分流，不让压缩插入回复序列；跨副本不能依赖 seq 相同 |
| [报告聚合](../packages/agent-session/src/agent_session/usage/service.py) 跳过无普通明细且无错误的会话；[分布](../packages/agent-session/src/agent_session/usage/distribution.py) 使用最近秩分位数和固定桶 | 压缩结果在跳过前接收；复用分位数，不照搬普通回复的固定 Token 桶 |
| 已核对 DSH 0.3.0-rc.3 的 `dsh-compaction/src/types.ts`、`dsh-compaction-basic/src/{region,summarizer}.ts` | 默认实现先写 start，再写 summary、替换消息、end。`usage` 可选；失败可有带 error 的 end。摘要与 rawOutput、包装消息不同。源码合同不等于所有历史日志均已验证 |

## 4. 详细设计

### 4.1 入口和读取路径

已有命令示例：`agent-session usage --source dsh --directory . --since 2026-12-01 --until 2026-12-17`。不加参数。以下新增输出均为拟议行为。

```mermaid
flowchart TD
  A[发现文件并按目录筛选] --> B{有时间条件?}
  B -->|否| D[按会话读取合格副本]
  B -->|是| C[原 requests 探测同时记压缩候选]
  C -->|普通命中或不确定| D
  C -->|仅压缩候选| E[仅收集压缩证据]
  C -->|均未命中| X[跳过]
  D --> F{事件类型}
  F -->|普通| G[原 Tracker 和用量统计]
  F -->|压缩或替换| H[文件内关联并校验快照]
  E --> H
  H --> I[会话内副本对账和状态判定]
  I --> J[按归属时间过滤并汇总]
  G --> K[原报告]
  J --> K
```

有时间条件时，在现有探测中为 DSH `requests` 的 Decision 增加压缩候选标志。遇到窗口内或时间不可判定的 start、summary、end 记标志，继续原普通命中判断；仅替换消息不触发。普通命中仍可早停，因其后会全读。按会话取普通候选和压缩候选的并集，取回目录允许的所有版本。不能把压缩标志改成普通 `hit`，否则可能改变效率统计与旧错误范围。

```mermaid
sequenceDiagram
  participant Q as usage
  participant R as 现有会话读取器
  participant C as 压缩采集器
  participant U as 普通统计
  Q->>R: 打开候选副本，沿用快照和继承边界
  loop 每个有效记录
    alt DSH 压缩证据
      R->>C: 提取必要标量、长度、引用
    else 普通候选中的原有事件
      R->>U: 原事件流，不含压缩证据
    end
  end
  R-->>C: EOF 或读取异常，核对文件身份
  C-->>Q: 副本对账后返回已筛选结果及诊断
  U-->>Q: 原报告数据
```

这是同步离线读取，不另起扫描器、不新增第三遍文件读取、不写状态。每次查询独立重算。对仅压缩候选沿用 `open_session` 与有效历史边界，不启动普通 Tracker；普通候选在同一遍迭代中采集。替换事件只用于校验，不保留正文、rawOutput、工具结果或完整历史序列。

### 4.2 事件合同和状态判定

以文件内有效事件顺序关联；主键为 DSH `session_id + data.compactionId`（均为非空字符串），不是 turn、时间或模型。一次重试使用新 ID 则另计。事件时间沿用 DSH 毫秒时间解析；序号只在单副本内用于引用校验。

| 输入 | 必要证据及处理 |
|---|---|
| `compaction/start` | 建立尝试，保留 seq、时间、行号；允许手动压缩的 `turn: null`，不要求存在普通轮次 |
| `compaction/summary` | 读 `summary` 文本块、`shadowedTokenCount`、`provider`、`model`、可选 `usage`；临时保留 seq 和 `shadowedRange` 校验替换。不要读取 `rawOutput` 来补值 |
| `user/message` 且 `surfaceOp.op=replace` | `sourceEventSeqs` 包含本次 start 和 summary 序号，且替换起止与摘要范围一致才确认为本次替换。无关替换忽略；旧版本缺引用不凭相邻行猜测 |
| `compaction/end` | 同 ID 关闭。存在字符串 `error` 为明确失败，仅保留分类，不输出错误内容。非法类型视为证据冲突 |

| 证据（按优先级） | 最终状态 | 归属时间 |
|---|---|---|
| 同 ID 存在不可调和的多个摘要、相反结束结果、引用冲突或顺序矛盾 | `incomplete`，记冲突，不选任一版本的指标 | 开始时间；下述缺失规则适用 |
| 唯一明确错误结束，即使失败前没有摘要 | `failed` | 错误结束时间 |
| 依序出现开始、摘要、匹配替换和无错误结束 | `succeeded` | 摘要事件时间 |
| 其他可识别尝试，包括只有 start、缺替换、只有摘要或未关闭 | `incomplete`，不是明确失败 | 开始时间；无开始事件时取首个可定位生命周期事件 |

成功表示替换已提交，不要求所有可选指标存在。无 ID 的孤立生命周期记录只诊断，不制造尝试。按状态选定事件后若时间非法，无时间条件仍保留并标 `null`，有时间条件不纳入并提示无法归属；不按文件修改时间补齐。先收齐文件再过滤，按现有时区、日期和时间戳边界执行。跨日成功只在摘要所在日出现。活动日志后续补齐会重新分类，历史查询结果可能随之变化。

**副本与故障**：先在各文件独立校验，再按主键对账。相同事件重复只算一次；比较事件种类、时间、结束结果、模型、指标和正文的临时内容摘要指纹，忽略迁移重编号与文件路径；替换只比较已校验的逻辑关系。兼容前缀取完整版本，不拼接两个残缺版本；不可比时按冲突处理。等价副本按路径、行号稳定选取。指纹只在进程内使用。`source_changed` 撤销该副本全部证据；坏行或截断保留可独立核实的记录，标记覆盖不全，不跨损坏段推断成功。继承/分支历史由原读取器排除。无法对账的冲突以最早有效开始时间归属，无开始则用最早生命周期事件，同时记录诊断。

### 4.3 输出合同（拟新增）

`schema_version: 1` 保持。请求来源为 `dsh` 或 `all` 时增加顶层 `compactions`；仅 `codex` 不新增。混合查询该对象只含 DSH。字段由压缩采集器生成、`usage` 聚合并输出 JSON，无持久存储。

| 字段 | 类型和约定 |
|---|---|
| `compactions.source / complete` | 固定 `dsh` / 布尔值。来源不可用、读取缺口、无法归属、冲突或证据不全为 false；纯用量缺失由指标覆盖率表示。完整但无样本为 true |
| `summary` | 总体统计对象，含 `attempt_count`、`succeeded_count`、`failed_count`、`incomplete_count`、`session_count`（非负整数）、`sizes`、`request_usage` |
| `models[]` | 按 `provider + model` 分组，附同结构统计。缺项填 null，不用会话模型回填；失败无摘要时归未知组。按供应商、模型排序，null 在后 |
| `sessions[]` | `session_id` 加四项尝试计数，按会话 ID 排序；不写入原报告的普通 sessions |
| `results[]` | 每个有身份且命中的尝试一行，见下文。按归属时间、会话 ID、压缩 ID 排序，未知时间在后 |
| `diagnostics[]` | 固定原因码、可用的 `session_id`、`compaction_id`、`path`、`line_number`；按原因与位置去重。仅输出定位信息，不输出日志片段 |

明细固定包含 `session_id`、`compaction_id`、`status`、`timestamp`（带时区 ISO 8601 或 null）、`path`、`line_number`（归属事件位置）、`provider`、`model`（字符串或 null）、`sizes` 和 `request_usage`。所有指标均为非负整数或 null；拒绝布尔、负数、字符串和小数，真零保留。汇总字段与明细指标同名，但值为统计对象。

| 指标组 | 明细字段及来源 | 汇总分母 |
|---|---|---|
| `sizes` | `summary_chars`、`summary_utf8_bytes`：顺序读取 `data.summary` 中 text 块的 `text`，不加分隔、不 trim、不做 Unicode 归一化；按码点和 UTF-8 编码长度求和。不含包装、原始输出和保留消息 | 仅成功尝试；失败或不完整行 sizes 值均为 null |
| `sizes` | `shadowed_tokens` ← `data.shadowedTokenCount`，不是请求输入量 | 同上 |
| `request_usage` | `input_tokens`、`output_tokens`、`reasoning_tokens`、`cache_read_tokens`、`cache_write_tokens`、`total_tokens` 分别读 `data.usage` 中同名 camelCase 字段 | 全部尝试；只累计唯一可信摘要事件报告的值。失败前无用量记未知，不能推断请求是否发生 |

非文本块不计；缺失数组、没有有效文本、损坏的文本块或无法编码时正文两项均未知并诊断，不能把残缺正文当短摘要。模型和指标独立缺失，不把推理加到输出，也不推导总量。压缩请求统计代表可观测用量，不等于完整账单。

每项统计含 `known_count`、`unknown_count`、`known_sum`、`min`、`max`、`mean`、`p50`、`p90`、`p95`、`p99`。最近秩取升序第 `ceil(p × n)` 项，偶数样本 P50 为较小的中间值。无有效样本时计数照常、和及分布值为 null。空查询返回零计数和空列表。恒等式：三种状态之和等于尝试数和明细行数；模型与会话各自尝试数加总等于总体；每项已知加未知等于该组分母。

**诊断与兼容**：新增语义问题仅写 `compactions.diagnostics`，例如 `missing_compaction_id`、`unattributed_time`、`missing_replacement`、`missing_end`、`identity_conflict`、`invalid_summary`、`invalid_metric`。明确业务失败计 failed，不等同扫描失败。旧路径已有的读取、来源及快照错误沿用原顶层状态和退出码，并在影响 DSH 压缩覆盖时反映到 complete；仅新增路径发现的缺口不改原退出码。可定位的问题随归属时间过滤，无法判定范围的读取或身份问题保守提示。无用量不伪造零，旧版缺证据不降级为成功。

## 5. 技术改造对比

以下为相对文首基线的拟议差异，非实际 diff。

| 职责 | 基线 → 拟改动 | 保持项 |
|---|---|---|
| `scan/messages.py`、`scan/service.py` | DSH requests 排除非助手记录 → 识别压缩证据并独立标记时间候选，保留原候选判定 | 不走 `location`，不改 dialogue、原 usage_evidence 或 Codex |
| `usage/common.py`、`usage/service.py` | 普通流直接进入 Tracker → 同步分流、文件完成后提交，压缩结果先于普通空会话跳过逻辑接收；仅压缩候选隔离 | 原普通调用去重、错误、效率统计不读压缩对象 |
| 拟新增 `usage/compactions.py` | 无压缩责任方 → 文件内关联、会话副本对账、各层统计和诊断 | 不增加外部服务、配置、依赖、索引或单独 CLI |
| `usage/distribution.py` | 将已有排序与分位数计算提取成可共用的小函数 | 原 `distribution` 输出与桶边界不变 |
| 包说明及 `tests/test_agent_session*.py` | 增加样例、覆盖口径、兼容和异常验证 | 旧消费方可忽略新增键；严格键集合消费方需更新。回退代码即可，无数据迁移 |

## 6. 验证设计

| 编号 | 环境与独立预期 | 证据要求 |
|---|---|---|
| V1 · G1/G2 | 本机用 `agent-session scan --source dsh --directory .` 定位，核验真实成功事件链、替换引用、时间、正文长度和用量；有条件时核对历史版本 | 至少一条真实成功记录与 CLI 逐项对账，仅留脱敏数值及位置。无样本则标受阻，不能以合成样本替代 |
| V2 · G1 | 构造手动、自动、同轮多次、失败前后有无摘要、缺 end、不同 ID 重试、错误引用、无关 replace 和 prune | 每种状态及归属逐条符合 §4.2；失败已有用量只进请求统计 |
| V3 · G2 | 两段文本 `中` 和 `A🙂` 应为 3 码点、8 字节；另测空白、多块、损坏、缺用量、真零、负数和布尔。输出 `[0,10,20,90]` 加一个未知 | 有效 4、未知 1、和 120、均值 30、P50 10、P90 90；同名不同供应商分开，未知模型不丢失 |
| V4 · G1/G3 | 纯压缩窗口、跨日、边界时间、目录排除、继承历史、迁移重编号、重复或冲突副本、坏行、截断、文件替换 | JSONL 与 Zstandard 样本验证无漏计或重复，缺口可见；同次跨日只归属一次 |
| V5 · G3 | 同一冻结样本在基线与改后分别运行 scan、usage 的 dsh/codex/all，含空来源、无压缩和仅压缩；真实和合成证据分开 | 去掉新增键后原 JSON 与退出码一致；正文及错误哨兵不出现在输出；验证无第三遍读取 |
| V6 · 工程 | 仓库环境执行 `uv run pytest tests/test_agent_session*.py`、`uv run ruff check .`、`uv run pyright`；核对说明和实际 CLI 输出 | 记录各命令、版本、结果和跳过项。仅运行相关包测试，无打包变更不执行全工作区构建 |

## 7. 执行单元

1. **U1 真实合同与基线**（未开始）：获实施授权后解决只读样本解压环境，完成 V1 输入核实并冻结 V5 对照。若真实替换引用或身份语义不同，先修订 §4；改变成功定义须重新确认。
2. **U2 采集与对账**（未开始，依赖 U1）：扩展候选和分流，实现关联、去重、异常与时间裁剪，验证 V2、V4 和普通流隔离。
3. **U3 报告与回归**（未开始，依赖 U2）：接入指标、聚合、输出和说明，完成 V1 实际对账、V3、V5、V6，按真实 diff 更新 §5 并回写本文件。

## 8. 验收状态

V1–V6 功能验收均未执行。实施后逐项记录实际结果和证据，并复核完整性、正确性、一致性、工程合理性与证据充分性。真实样本缺失、关键场景未验证或实现提交无法对账时不关闭。

## 9. 实施结果与修正

2026-12-18：仅完成方案 A 详设。项目范围的 DSH 扫描返回 12 个文件，状态 completed，无警告或错误。本机缺少 `zstd` 命令，使用现有 Python 依赖的尝试因 `uv` 缓存写入受限未启动，故未核实压缩样本数量及字段。以上是设计调查，不是集成测试。尚无实现记录。

## 10. 结论与下一步

待实施授权。由实施方从 U1 开始核实样本；若项目没有真实成功样本，需用户提供脱敏样本或指定可检查的其他范围，再由实施方对账。不得为取样主动触发压缩或改动会话。尚未交付功能，未关闭。
