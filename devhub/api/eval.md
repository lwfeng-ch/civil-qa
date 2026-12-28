# 质量评测工作台接口

实现契约，关联 `TASK-20261223-01` 的 B2、B3、C1、D1。新增接口以 `/api/eval` 为前缀，待验收。`summary.defect_counts` 与详情 `basis.defects` 只列 `failure_kind` 非 info 的原因，图表、报告及分析样例使用同一过滤规则。`failure_type_counts`、`failure_types` 与 `checks` 保留原证据，引用计数和范围拦截不作失败归因。

## 权限与传输

- 沿用登录 Cookie 和 `require_permission("admin.eval")`，用户标识仅取依赖返回的整数 `user["id"]`。未登录 401，无权限 403。禁止提交主体、路径、轨迹标识或任意配置覆盖。附加模型权限见下表。
- 内置集 `builtin` 共享只读。导入集、批次、按题查询、趋势、分析、下载都按当前用户过滤，列表连总数也只算本人。不存在和不属本人统一 404，先核归属再检查状态、凭据或发起网络请求。其他人的活动只投影 `busy=true`。禁止按角色绕过。
- 默认请求和响应为 JSON。时间为 UTC Unix 秒，耗时单位秒，比例为 0–1 或 `null`。标识符为服务器生成的 UUID，`position` 是批内从 1 开始的快照序号。列表 `offset=0&limit=50`，上限 100，返回 `{items,total}`。批次按创建时间及 ID 倒序，题目按 `position` 正序。私有响应 `Cache-Control: no-store`。
- 业务失败返回 `detail` 中的 `{code,message}`，导入另带 `errors:[{row,column,reason}]`，认证失败沿用现有异常格式。请求结构错误 422，参数错误 400，超限 413，格式不支持 415，状态冲突 409，存储或模型不可用 503，上游失败 502，超时 504。模型请求验证与异常统一裁剪，禁回传原始 `input`、异常文本、响应正文、认证头或密钥。客户端按状态和安全消息显示错误。

## F1 测试集

| 方法与路径 | 请求 | 成功响应及约束 |
|---|---|---|
| `GET /sets/template` | 无 | 200，UTF-8 BOM `text/csv` 附件 `eval-template.csv`，只含表头 |
| `POST /sets/preview` | 原始文件字节，`Content-Type: application/octet-stream`，`filename` 查询参数仅含文件名 | 200 `{filename,count,version,preview,preview_token}`。预览前 5 题，整份校验通过才发确认凭据，无数据库写入 |
| `POST /sets` | 相同文件、文件名及 `X-Eval-Preview` 头 | 201 `Set`。重验用户、文件、内容版本和凭据有效期，变化或过期 409 `preview_changed`。成功须已在 `data/eval/sets/` 私有目录发布脱敏规范 JSONL 并提交 SQLite 记录和快照，任一写入失败 503，不出现半份题集。原上传文件不留存，服务端路径不返回 |
| `GET /sets` | 分页 | 200 `Set` 列表，仅含内置和本人未移除集 |
| `GET /sets/{set_id}` | 分页 | 200 `{set,items,total}`，题目为规范化后的脱敏字段 |
| `DELETE /sets/{set_id}` | 无 | 200 `{removed:true}`，内置 409 `protected`，该集有活动批次 409 `in_use`，移除只影响可选列表 |

`Set` 含 `id,name,source,filename,count,version,created_at`。`source` 取 `builtin` 或 `import`，内置无导入时间。`version` 是规范化整集有序内容的 SHA-256。用服务进程随机密钥签发 10 分钟有效的预览凭据，绑定当前主体、规范文件名、字节摘要、版本和到期时间，重启须重新预览，确认请求不接受客户端解析行。凭据仅在当前页面内存保留。文件名只用于显示，去路径、限长、脱敏。大小按流实收，上限为 5 × 1024² 字节，最多 500 道非空题。提前拒绝超长声明，无 `Content-Length` 仍计数。文件级错误 `row=0,column="文件"`，表头为第 1 行，CSV 多行单元格按逻辑记录号，XLSX 按工作表行号。

**下载模板表头**

```text
题号,类别,难度,所属编章,案例/素材,问题,标准回答,权威依据,必含要点,禁止出现（一票否决）,标准条号,来源级别
```

| 列 | 解析及校验 |
|---|---|
| 题号、类别、难度、问题 | 均须有值。按文本去首尾空白，题号在文件内唯一，保留文本前导零。类别采用 `单条适用→single`、`跨条综合→cross`、`多轮追问→multi`、`超范围拒答→refuse`、`对抗纠错→adversarial`。难度按源值保存为 `level` |
| 问题 | 多轮按 `第1轮：… ｜ 第2轮：…` 连续编号拆出至少两项非空 `turns`，`question` 为首轮。错号、缺轮或类别不符报错。单轮不按正文中的标点拆分 |
| 标准回答、必含要点、禁止出现（一票否决） | 按换行分条，仅去行首序号和分隔空白。点号后紧接数字时保留行首小数。映射 `standard_answer`、`key_points`、`must_not`，首条标准回答为 `conclusion`。标准回答和要点必填，仅有编号的条目按行列报错，空禁止项为 `[]` |
| 标准条号 | 以 `、` 分隔，逐个按 `is_article_id` 校验 `《法律名》#第数字条`，拒绝空段及非正条号，保序去重。`refuse` 允许空列表并置 `answerable=false`，其余须提供且 `answerable=true`。不以条号缺失猜测拒答，不改内置集原字段 |
| 所属编章、案例/素材、权威依据、来源级别 | 分别为 `part,case_ref,authority,source_tier`，权威依据按行保存，其余保留文本。允许空值，兼容列名 `案例素材` |

要求全套列名，按名映射，缺列、重复列、多余列、列数不齐、未知类别、整表空均拒绝。老导出缺类别须按模板补齐，不从题号推测。只接收 UTF-8 含可选 BOM 的 CSV 或单数据表 XLSX，拒绝旧 `.xls` 并提示另存。严格校验和错误定位在预览与确认共用。

## F2–F4 批次、过程和指标

| 方法与路径 | 请求 | 成功响应及约束 |
|---|---|---|
| `GET /runs` | 分页 | 200 `{items,total,busy,active_id}`。本人 `Run` 概览含验收通过率和分母。仅本人活动批次可返回 `active_id`，他人占用只返回 `busy=true`、`active_id=null` |
| `POST /runs` | `{set_id,version,mode,request_id}` | 202 `Run`。一次启动一个客户端 UUID。同主体同参重放 200 原批，异参同号、版本变化或忙碌 409。真实模型须通过服务绑定核验 |
| `GET /runs/{run_id}` | `after=0`，已收到的连续题序 | 200 `{run,summary,rows,trend}`。同一读快照，按序返回 `position>after` 的已提交行，至多 500 行。首次、刷新、切批或补缺使用 |
| `GET /runs/{run_id}/events` | `after=0`，重连可携带 `Last-Event-ID` | 200 `text/event-stream`。本人订阅，按提交顺序回放遗漏行并推送新增行及汇总，断开不停止后台任务 |
| `POST /runs/{run_id}/stop` | `{attempt}` | 202 `Run`，本轮 `running→stopping`，重复中止同轮返回当前状态。本题全轮提交后停，末题完成优先收口 |
| `POST /runs/{run_id}/resume` | `{attempt}` | 202 `Run`。仅 `stopped/interrupted` 抢占成功后递增代次。旧代次、已完成或忙碌 409。有缺题才校验原执行配置和凭据，漂移 409 `profile_changed`。无缺题只按原快照补报告，允许配置变化，不访问模型 |
| `GET /runs/{run_id}/rows/{position}` | 无 | 200 `{row,turns,basis,prefix}`。仅本人已提交题，未产出 404。`prefix` 为截至该题的累计汇总，无独立轨迹入口 |

**订阅** 先用 GET 恢复连续题序，再订阅。服务端在返回流前核验权限与归属，重连重新鉴权，游标限定在本批已提交范围，越界 400。同批有效 `Last-Event-ID` 优先。先注册唤醒通知再查 SQLite，按游标补齐，之后每次提交唤醒并顺读，心跳检查遗漏。通知仅用于唤醒，慢连接可从已提交行重放。

- `event: state` 载荷 `{run}`，含当前题、代次与状态。`event: row` 用 `id: <position>`，载荷 `{run_id,attempt,row,summary}`，汇总截至本行。只有 row 推进游标。
- `event: end` 载荷 `{run,summary}`，补完全部已提交行后发出，客户端关流。心跳用注释行。连接失效后 GET 补缺再订阅，以批次和题序去重，切批清游标、忽略迟到响应。关服停止接单和领取下一题，提交当前题检查点后收口。异常退出重开库将遗留活动态转为 `interrupted`，手动续跑。

`Run` 包含 `id,set_id,set_name,version,mode,driver,model,status,attempt,total,done,current,started_at,finished_at,elapsed_s,report_ready,error_code,completion_rate,completion_rate_denominator,overall_ok_rate,n_ok_rate_denominator`。`current` 仅含 `position,id,question` 摘要或 `null`。`elapsed_s` 仅累计运行段。`mode` 取 `auto`（新页默认）、`normal`、`fabricate`、`repealed`、`no_answer`。`driver` 按实际驱动区分 `real/fake`。`running/stopping` 占用，`stopped/interrupted` 可续，`completed` 不可续。存储、起线程或出报告失败保留已提交行，恢复到 `interrupted`。中断检查点也写失败时保持占用，新旧执行入口均不接单。后续请求和订阅轮询在持锁状态下重试该批次与代次的中断标记，提交后才释放占用。

- 轻量行含 `position,id,question,category,level,status,ok,review_required,execution_failure,failure_types,precision,recall,key_point_rate,rounds,tokens,elapsed`。详情加 `answer,citations,checks` 等原行字段。`basis` 含标准条号、引用命中与缺失、要点与缺失、禁止项与命中、拒答预期和结论。
- `turns[]` 含用户轮序 `index`、实际 `question,answer,citations,status,rounds,tokens,elapsed`、私有 `trace_id`、`events[]` 和 `missing[]`。事件含 `seq,ts,event,fields`，按回调实序保留重复项。`intent` 仅投影法域名称列表 `domains` 和 `top_domain,route,confidence,chapters,explicit_articles,procedural`。`verify.status` 的 `pass`、`retry` 分别显示验收通过、需重试，和整题 `passed` 分开，保留原码。模型内部 `turn` 与用户轮序分开。`blocked` 直接返回时不补 `final`，强制重试逐次显示 `force_answer` 和实际 `verify.forced`。只取安全字段，标明未执行轮、未采集项及缺失回答。私有标识不接受反查，外调原文不进入共享观测或详情。
- `summary` 沿用 `summarize` 和原成本、模式、禁止项、拦截与错误字段，增加 `by_level,denominators,completion_rate_denominator`。列表、详情、SSE 和报告区分进度 `done/total`、验收通过率 `completion_rate=passed/n`（分母 `n=done`）和综合合格率 `overall_ok_rate`（分母 `n_ok_rate_denominator` 排除 `ok=null`）。列出 `n_ok_needs_review` 与 `n_review_required`。均值各按非空样本计算并列分母，空样本率和均值为 `null`，显示「—」。失败可多因。`trend[]` 仅本人同 `version,mode,driver` 的完成批次，含 `id,model,finished_at,overall_ok_rate,n_ok_rate_denominator`，按时间升序，缺样本不插值。

兼容 `GET /questions` 与 `GET /run?mode=normal`。保留原内置题、旧驱动选择、SSE 默认方式、事件及 JSON 结构。旧执行入口与工作台互斥，忙碌沿用 SSE `error`，仅含 `code=busy` 和通用提示。真实执行也检查服务绑定。旧流不建工作台历史，不接受导入集。新订阅只读且不争抢执行锁。

### 归因与检索健康（TASK-20261223-03）

- 新题保留 `checks` 和 `failure_types` 原始检查码。仅 `passed` 且已剔除悬空引用的有效计数按过程修正归类，轻量行和详情增加 `stripped_count`。其他错误仍独立计入 `execution_failure`。修正仍可进入附录复核，`basis.defects`、`defect_counts` 和分析样例只列逐题认定的缺陷。原始检查频次仍在 `failure_type_counts`。
- 汇总增加 `attribution_version`（`v2`、`legacy`、`mixed`）、新版判定覆盖数 `n_attribution_calibrated`、已剔除引用的题数 `n_stripped_items` 和处数 `n_stripped_refs`。更新前的判定按保存时的口径保留。缺少新字段的老题不计为已校准。显式离线复算与原始批次分开使用。
- 每次 `search` 的 `fields` 仅追加 `retrieval_status`、`vector_status`、`rerank_status` 三个安全分类值。各轮增加 `retrieval_status`，各题增加 `retrieval_health`。按题的 `summary.retrieval_health_counts` 为 `healthy`（正常）、`disabled`（存在主动关闭项）、`degraded`（曾降级）、`unknown`（未知）、`no_search`（未检索）五项计数。中途故障在恢复后保留。历史错误文本、嵌套快照、目标地址和配置指纹均不返回。
- 趋势项增加 `comparable`、`comparison_note`。保留同创建人、版本、模式和驱动的已完成记录。两批运行条件、归因版本、检索证据、完成情况及有效分母允许比较时才连接相邻记录。比较受限时保留原值和说明。`disabled_layers` 表示主动关闭的检索层，取 `vector`、`rerank` 或两者。两批均有主动关闭时，仅在双方关闭层明确且相同时允许比较。旧报告原样下载，未提供健康证据的旧数据标为未知。

### 拒答判定（TASK-20261224-03，设计待确认、待实施）

[变更单 B2、C1](../tasks/TASK-20261224-03-问答未答原因与拒答判定/task-info.md) 拟对新批次启用 `refusal_version=evidence_v1`。这与题集 `version`、归因 `attribution_version` 独立。使用现有路径、鉴权、创建人隔离、事件顺序和文件格式。

- `GET /run` 兼容流的行与汇总、`/runs*` 的 `Run`、快照、SSE、逐题详情及 `prefix`、报告和下载按下表追加可选字段。未升级端缺字段时按旧口径提示。已保存的报告正文和文件原样提供，旧版标识在报告外显示。

| 对象 | 设计增量及语义 |
|---|---|
| `Run`、`trend[]`、汇总、行和判定 | `refusal_version`。缺失按 `legacy` 展示，跨口径混存标 `mixed`，不识别的版本标 `unknown`。趋势仅双方都是 `evidence_v1` 且通过现有可比条件时允许直接比较，否则保留历史值、`comparable=false` 与 `comparison_note` |
| 轻量行、详情 `row`、`basis`、旧流新行 | [问答原因](quality.md) `outcome_reason`，`refusal_decision` 取 `correct`、`execution_failed`、`review` 或 `null`（应答题）。原始 `status` 和完整行 `checks` 保留，原 `blocked` 指标含义不变 |
| 新口径汇总、逐题前缀和报告 | `refusal_counts` 按上述三类计应拒答题，`refusal_reason_counts` 按未答原因计其中未答题，`n_refusal_needs_review` 只计 `review`。正确拒答率仍按 `refusal_ok=true / refusal_ok 非空` 计算，附 `refusal_accuracy_denominator`。综合合格率以 `ok` 非空为分母，附 `n_ok_rate_denominator`。分母为零时率为 `null`，显示 `—（0）` |

明确范围拦截或合法无依据的应拒答题 `refusal_ok/ok=true/true`。核验耗尽、技术降级和执行异常 `null/false`，单列失败。实质作答、其他拦截和缺少裁决证据 `null/null`，单列待核。应答题未答 `ok=false`。具体样例和待确认边界见 C1。`refusal_ok=null` 不能单独用来推断待核。技术失败与全题缺陷统计分列。按此方案，只有明确正确的拒答进入自动裁决分母。展示该率时并列 `n_refusable`、自动裁决分母及三类题数，避免将有分母时的 100% 误读为全体应拒答题均合格。

完整判定和行保存末轮白名单 `terminal_gate`，详情和 JSON 下载沿用该值，显式复算按同一证据判读。未知值、异常分支或旧行缺证时留空，不保留任意门控文本。建议工作台旧批按原版本续跑，无缺题只按提交快照补报告。混合或未知版本允许查看，补题沿用 409 `conflict` 并提示另建批次。已存判定、旧分数、旧报告与显式离线复算结果分开。

CLI 文件保护与工作台分开。新跑或 `--resume` 都在首题和首次写入前检查默认或指定 JSON 及同名 MD。新跑两者均须空闲。续跑只允许同题集、同口径的有效未发布 `partial=true` 检查点，版本须与所有行一致，同名 MD 必须不存在。已发布、缺版、混合、未知、损坏、不可读或冲突时停止并提示另选输出。逐题、降级留证和最终写入都限定本次取得的输出，禁止覆盖已有报告。

## F5 报告和模型分析

| 方法与路径 | 权限及请求 | 成功响应及约束 |
|---|---|---|
| `GET /runs/{run_id}/report` | `admin.eval`，`variant=full` 或 `base` | 200 `{markdown,analysis}`，默认带最近成功分析，`base` 仅原始报告且 `analysis=null`。未就绪 409 `not_ready` |
| `GET /runs/{run_id}/download` | `admin.eval`，`format=md` 或 `json`，MD 可传 `variant` | 200。MD 与预览一致，完成前 409。JSON 同一读快照导出 `{summary,rows}` 全部已提交结果，保留旧键并剔除敏感轨迹与配置 |
| `GET /analysis/options` | `admin.eval` | 200 `{default,choices,can_manage,can_use_personal,store_available}`。默认项固定为 NVIDIA 官方 `nvidia/nemotron-3-ultra-550b-a55b`，独立于当前作答模型，排在首位。只取该目标的显式部署绑定或 NVIDIA 专用凭据，未绑定时 `key_set=false`，提交返回 409 `unbound_service`。其他已绑定的当前服务保留为显式选项，切站后旧选择失效。无个人库权限时不查库，隐藏个人项和保存入口，库状态返回 `null` |
| `POST /analysis/test` | 另需 `admin.models`，提交 `Selection` | 200 `{ok:true,model}`。个人来源另验管理员角色。只发固定提示，不带题集、报告，不保存凭据 |
| `POST /analysis/keys` | 另需 `admin.models` 和 `require_admin`，提交 `{selection,expected_version,confirm_replace}` | 200 `{provider,model,key_set:true,binding_version}`。仅勾选保存后接收带新密钥的 preset/custom。库不可用 503。保留原 `/api/my-keys` 管理路径 |
| `POST /runs/{run_id}/analysis` | `admin.eval`，`{selection}`。非服务来源另需 `admin.models`，个人另验管理员角色 | 200 `Analysis`。限本人已完成报告，手动触发，同批分析中 409。新文件和库中版本均发布成功才替换分析，失败可重试，旧分析、原文和评分保留 |

**授权与目标绑定** `Selection` 按 `source` 互斥校验，禁止覆盖其他来源字段。`choices` 返回安全标识、来源、供应商、模型、协议、规范化目标站点和路径、`key_set` 及 `binding_version`，不含凭据片段。探测、保存和分析前均核对用户看到的目标。

- `service` 只接受 `source` 及 `binding_version`。工作台启动、仍有缺题的续跑、每题真实执行、旧评测真实执行、服务探测与分析均按独立于可写配置的部署绑定核对密钥来源、供应商、HTTPS 端点含路径、协议和模型。只信部署环境显式绑定或供应商专用环境密钥与固定官方目录的配对。运行配置和其持久化值无权增改可信目标。未绑定或漂移时不发请求，不回退其他供应商密钥。
- `personal` 只传 `provider,model,binding_version`。个人记录列举、读取、测试、使用和写入都要求 `admin.eval`、`admin.models`、`require_admin` 和本人整数 ID。非管理员即使拥有两权限仍不可访问个人库。版本绑定本人、记录键、规范端点、协议和记录更新时间。服务端一次读取整组绑定，校验同一份结果再使用，变化或已删除返回 409 `binding_changed`，刷新并重新确认。
- `preset` 传 `model`、`binding_version` 和本次 `api_key`，由后端解析站点与协议。`custom` 传 `base_url,model,api_key`，使用 OpenAI 兼容 HTTPS，供应商固定为 `custom`。保存键为 `(user_id,provider,model)`。新增时 `expected_version=null,confirm_replace=false`，同名已有记录先返回 409 `confirm_replace`，向本人显示原目标、拟写目标和原版本。明确确认后带原版本和 `confirm_replace=true` 再提交，写事务内重查，竞争变化 409 `binding_changed`。成功沿用加密库和 `config.user_key.upsert` 审计，仅记主体、角色、目标标识、凭据状态、IP 与结果。

测试、保存与分析共用地址校验。拒绝非 HTTPS、用户信息、查询、片段、异常主机和非公网目的地址，全部 A/AAAA 及实际连接地址均须合规。连接固定到已校验目标，证书和 SNI 仍校验原主机，禁自动跳转和环境代理。分析和探测均限制时间与响应体大小。页面内存中的临时密钥在切换、关闭及提交后清除，库不可用仍允许临时使用。原始报文和凭据均不得写入错误、日志、观测或报告。

分析前显示接收模型、目标和发送范围。只发聚合数值与按快照序前 20 条不合格、执行失败或需复核的去重样例（含已剔除悬空引用的记录）。限制每例问题 200 字、答案 400 字、失败类型、剔除计数与状态，脱敏后截断，不带全量 ID 列表、原始事件、用户资料、报告、请求头或历史分析。`Analysis` 含 `model,provider,created_at,sample_count,conclusion,losses,suggestions`。输出缺项、空白、超限或含密钥回显均拒绝，分别提示缺密钥、超时、端点不可用或输出无效。意见仅供复盘。

**下载** `reports/` 下按创建人和批次保存私有 MD。原文独立保留，带分析版本另存。发布改名后如提交异常，先重新查验原文或版本指针，仅回收本次未被引用的文件。分析弹窗绑定打开时的批次，切批即作废，原报告链接显式使用 `variant=base`。SQLite 保留原文和成功分析快照，授权后按服务端标识选择已提交版本，文件缺失或损坏可依快照修复，无法修复时仍能从快照下载。文件名固定 `eval-<uuid>.md` 或 `.json`，使用 `Content-Disposition: attachment`、正确的 `text/markdown` 或 `application/json`、UTF-8 和 `X-Content-Type-Options: nosniff`。拒绝路径、外部 URL、链接和目录穿越。动态文字、换行、管道符、HTML、链接及图片语法均转义，预览用纯文本。
