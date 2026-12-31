# Pumpkin 功能清单与插件映射

> 依据：[FrontierCS/Pumpkin](https://github.com/FrontierCS/Pumpkin) 源码（commit `0d5e7c2`，2026-12-31 读取），全部 8 篇指南、42 个 crate 清单与 examples。
> 目的：逐项回答「这项功能插件怎么做，还是必须接外部组件」。实现范围以本文评审结论为准。

## 0. 先确认两件事

**「参考调度器」就是 Pumpkin。** 早先脱敏设计稿里的描述与源码逐项吻合：Rust CLI、Starlark 工作流、确定性事件驱动内核（`src/app/decision`："Decides a run's next actions from what has happened"）、containerd / EC2 / Modal 三种沙箱、`sandboxd` / `sandboxctl`、grants 权限模型、带预算的模型代理、隔离的 final call（judge）。一处对不上：脱敏稿提到的 git-bug 论坛在源码中不存在，实际对应物是 team 示例里的 board（一个经认证调用识别身份的留言板，见 §G）。

**Pumpkin 的定位与我们相反。** 它站在 agent 外面：假设沙箱里的代码不可信，用基础设施强制隔离、预算和记录。我们的插件运行在 agent 里面，天然做不到"防自己"。所以映射的总原则是：**编排、协作、记录、恢复的语义全部承接；强制类保障全部变成对外部执行端的对接面**。

## 1. 功能清单与映射

标记：**承接** = 插件直接实现（多数换成 GitHub/HF 原生机制）；**借鉴** = 吸收其语义/不变量，形式不同；**外部** = 插件只能对接，由执行端强制；**放弃** = 不做，效果由别的东西天然覆盖。

### A. 任务与工作流定义

| # | Pumpkin 功能 | 它解决什么 | 插件做法 | 结论 |
|---|---|---|---|---|
| A1 | Starlark 工作流语言（hermetic 求值、类型标注、`fmt`+lint、同输入必同输出） | 机器可检查地声明"谁、什么权限、什么预算、何时停" | 不要语言。同一信息改用：实验 Issue 模板 + 项目约定文档 + 三档自主性。校验由脚本做（见 A5） | 放弃（保留效果） |
| A2 | 角色系统：agent / target / runner / work target，每角色独立沙箱、独立 uid、独立资源声明 | 模板化隔离分工 | 多 agent 分工用 CC 原生 subagent、多会话、分支/worktree；真隔离的 target/runner 属于执行端 | 承接（软）+ 外部（硬） |
| A3 | 镜像 recipe 全 pin：base image digest、下载文件 checksum、git 仓库 full commit、lockfile 安装 | 环境可复现，tag=输入的 digest | **直接借鉴为硬性规则**：实验 Issue 的 Setup 必须含代码 SHA、环境（lockfile/镜像 digest）、数据与权重 revision；缺项显式列出 | 借鉴 |
| A4 | assets：按 size+SHA-256 校验的只读权重挂载 | 输入不可被实验篡改 | HF/MS revision 固定下载，下载脚本校验；强制只读属于执行端 | 借鉴 + 外部 |
| A5 | `pumpkin check`：不联网静态校验（引用、body 签名、价格、密钥文件、recipe pin），`check` 过不了不让 run | 把错误挡在花钱之前 | 插件脚本：交接前检查 Issue/manifest 缺项（没 pin 版本、没写判断规则、没写执行人），类似地"过不了不交接" | 承接 |
| A6 | 任务参数 `--arg`（类型化、带默认值） | 同一 workflow 复用 | 自然语言 + Issue 字段；无需类型系统 | 放弃 |

### B. 运行编排（driver / decision core）

| # | Pumpkin 功能 | 它解决什么 | 插件做法 | 结论 |
|---|---|---|---|---|
| B1 | 确定性决策内核：不做 I/O、不读时钟，同样的事件序列必产生同样的动作 | 可回放、可测试 | 不需要引擎本身。借不变量：所有状态转移写回 Issue/manifest；**同样的回执重复导入，状态和统计不变**（幂等） | 借鉴 |
| B2 | grants 权限模型：job function / output grant / session+lease，每个带配额（次数、秒数、payload 上限、传输字节） | 最小权限，agent 只能做被授予的事 | 软层面：分工约束与自主性档位写入项目规则，任何模式不得扩权（对应验收 F2/F3）；硬配额由执行端（Slurm 限额、API 配额）强制 | 借鉴（软）+ 外部（硬） |
| B3 | `sandboxctl ops` 自描述：agent 随时可查自己有哪些权限、每项还剩多少配额 | agent 不用猜边界 | **值得抄**：做一个 status 命令，agent/协作者一眼看到当前模式、分工约束、预算余量、在跑任务 | 借鉴 |
| B4 | agent output：save/submit/finish，保存即替换、锁定后拒绝后续 ops，保存+锁定原子 | 提交语义清晰，防结果反悔 | 结果由 executor 写回执；"锁定"= 回执落档后不可改，修订必须开新尝试 ID 并引用原 ID | 借鉴 |
| B5 | 三层截止：work deadline / finalize grace / hard end，外加每 call timeout | 失控必停，钱有上界 | 软停止：Continuous 的停止条件、检查点、预算核对（启动前先查暂停/预算再动手）；硬截止= 执行端 timelimit | 借鉴（软）+ 外部（硬） |
| B6 | final call：等全部工作结束、工作沙箱删光才运行，在 agent 够不到的 target 上出 verdict | 评分不受 agent 干扰 | verify skill 做"结论↔证据"对应；**可信打分必须独立方**：隐藏集放单独组织的 gated repo，评分由受信执行端出回执 | 承接（弱）+ 外部（强） |
| B7 | 多 agent 并行、动态并发（先查排队/预算/他人进度再加并发） | swarm | CC 原生多会话/subagent + 分支；"加并发前先查"写入 research skill 规程 | 承接 |

### C. 模型代理（route）

| # | Pumpkin 功能 | 它解决什么 | 插件做法 | 结论 |
|---|---|---|---|---|
| C1 | 封闭 model route：只放行列出的 API×模型；拒绝 provider-side state、hosted tools、URL fetch；头部白名单（凡带凭据/选账号/签名的头一律不传） | 防经由模型通道的数据外渗与越权 | 插件拦不住自己的模型流量。要此保障须在组织层加网关（如 LiteLLM/自建 proxy）；插件只负责把用量记进 manifest | 外部 |
| C2 | 预算：按价目表给每条路由记账（microusd），到上限拒绝后续请求（在途可超支）；无价目不开跑 | 花费硬上限 | 同上，硬上限在代理/账号配额。软层面：记录 reported usage，Continuous 每轮启动先核对预算来源。注意：**Pumpkin 自己也没有全 run 总预算**，只有按角色×路由条目的预算——"swarm 总预算"对谁都是组合出来的 | 外部（硬）+ 承接（记账） |
| C3 | 密钥隔离：沙箱永远拿不到 provider key，由 driver 代为附加；secret 不进子进程 argv | 防泄钥 | CC 云环境密钥本就由宿主托管（部分等效）；自备 GPU 执行端的密钥管理归执行端 | 外部/原生 |
| C4 | 模型请求/响应全记录：重复大字段按 digest 去重；被丢弃的头只记名不记值 | 审计且不泄密 | 借其纪律：训练/eval 日志入 HF 固定版本；敏感值一律不入档，记"有过什么"不记"值是什么" | 借鉴 |

### D. 沙箱与算力（providers）

| # | Pumpkin 功能 | 它解决什么 | 插件做法 | 结论 |
|---|---|---|---|---|
| D1 | 三 provider：containerd（本地）/ EC2（独占实例）/ Modal（gVisor、GPU、companions） | 沙箱供给 | 不自建。实验执行对接项目现有设施（Slurm/K8s/云），由 executor 声明自己的隔离水平 | 放弃 + 外部 |
| D2 | placement：按 CPU/内存/CPU 特性/GPU 型号选"最小够用 class" | 省钱 | Issue Setup 里声明资源需求，由执行端排班 | 外部 |
| D3 | 网络隔离：containerd 仅 loopback；EC2 只可达 gateway、禁 metadata；Modal 禁外联 | 防外渗 | 执行端职责；插件在 manifest 里记录执行环境声明，verify 据此定证据等级 | 外部 |
| D4 | hard end 自动回收：驱动死了，远端沙箱也会到点自毁 | 防资源泄漏 | 执行端 timelimit；插件侧对应物是"丢失状态"处理（F2） | 外部 |

### E. 运行记录（record）——借鉴密度最高的一块

| # | Pumpkin 功能 | 它解决什么 | 插件做法 | 结论 |
|---|---|---|---|---|
| E1 | append-only record：`log.jsonl` 只追加不改写；`sources/` 存求值读过的每个文件原文；payload 按 SHA-256 存一份；**沙箱无法改记录** | 可信史料 | 每次尝试一份终态 manifest（repo 内 JSON）：冻结 SHA/配置/数据版本 + 状态 + 回执 + 产物位置。"不可改"降级实现：正式结果由 executor/CI 写入 + protected branch；**真防篡改仍需外部**（agent 能改自己 repo 里的任何文件） | 借鉴 + 外部 |
| E2 | 幂等与冲突：重复导入同一回执无变化；同 ID 不同内容必须报冲突 | 统计不被重复污染 | 直接进比较/导入脚本的验收用例（设计稿 v0.3 已采纳） | 借鉴 |
| E3 | 状态机：queued/running/completed/errored + run 级 finished/failed/interrupted/**lost**；`driver.pid` 锁判定存活；reap 给 lost run 补写失败结局 | 中断不留悬案 | Issue/manifest 状态机**必须含 Unknown**：提交无回执时只查证不重提；恢复时按证据补齐，查不到就标未知 | 借鉴 |
| E4 | 费用核算：沙箱时长×class 价 + token×价目；**没价目= unknown，绝不当 0**；部分合计加 `+` 标记 | 账不说谎 | 比较工具同规则：缺失值不填零、部分统计显式标注、重复 seed 不重复计入 | 借鉴 |
| E5 | `record.json` 存"原样重跑这个 run 的完整命令"与构建版本 | 一键复现 | 每个实验 Issue 记录完整重跑命令 + 入口 + 版本 | 借鉴 |
| E6 | `wait`/`ls`/`show` 共享同一 progress 实现，`view` 起本地网页看 record、可取消 | 观测 | GitHub UI + 首页/findings 承担；专用 dashboard（9.2）维持暂缓 | 承接/暂缓 |
| E7 | 失败也是一等记录：每次 call 的失败原因、`stdout_tail`/`stderr_tail`、重试引用原尝试 | 负结果可追溯 | findings 记负结果；重试独立 ID 指向前次（v0.3 已采纳） | 借鉴 |

### F. 生命周期运维

| # | Pumpkin 功能 | 它解决什么 | 插件做法 | 结论 |
|---|---|---|---|---|
| F1 | `cancel`：SIGTERM→收尾→记 interrupted；`reap`：按 run tag 清扫残留沙箱并写回执；prune/retention 规则独立成 crate | 清得干净、删得有据 | 资源清理归执行端。语义承接：取消/中断也要落状态与原因 | 外部 + 借鉴 |
| F2 | lost run 流程：写了提交、没等到结局 → 不臆测，由 reap 查证后补记 | 防"幻觉成功" | **核心验收项**：在"提交无回执/上传中断/结果回帖但清单未写"三处分别打断，恢复时只查询不盲目重提 | 借鉴 |

### G. 团队与协作

| # | Pumpkin 功能 | 它解决什么 | 插件做法 | 结论 |
|---|---|---|---|---|
| G1 | controller：SSH 成员名单（forced command 记名）、每 job 独立 systemd 单元、密钥只进内存、空闲自关机、drain、自更新 | 团队共享一台跑 run 的机器 | 不自建。协作面改走 GitHub（Issue/PR/Review/Comment），共享算力属于执行端 | 放弃 |
| G2 | board 示例：留言板从**认证调用**取发帖身份，agent 无法冒充对方；公帖与私信分开；全部落 record 供复查 | 多 agent 通信防伪造 | GitHub 原生等效：评论自带账号身份；外部回执绑定提交者。**agent 间协调一律走 Issue/PR 评论，不另建通道**（正合 git-native 要求） | 承接（原生） |
| G3 | 诚实的边界声明："成员名单防事故、不防恶意成员"；"worktree 只隔离工作文件" | 不高估自己的安全性 | 照抄文风：插件文档明说哪些保障是约定、哪些是强制，谁提供 | 借鉴 |

### H. 分发与版本

| # | Pumpkin 功能 | 它解决什么 | 插件做法 | 结论 |
|---|---|---|---|---|
| H1 | launcher + `.pumpkinversion` pin + checksum 校验下载；文档/示例随版本内嵌（`pumpkin docs`） | 版本确定的分发 | CC plugin 市场/git 安装天然覆盖；文档随插件仓库走 | 放弃 |
| H2 | envelope 版本协商（major 必须一致）、record_version 拒读异版 | 跨版本兼容 | manifest 里带 schema 版本号，读端拒绝不认识的 major | 借鉴 |
| H3 | harness adapters：把 Claude Code / Codex 封进沙箱跑（pin 版本、模型变量全锁到路由允许的那一个） | Pumpkin 驱动 CC | 不需要——我们的插件自己就是 harness。反向有用：若将来要把"我们的 agent"交给受控执行端跑，这些 adapter 就是现成对接样例 | 放弃（备用） |

## 2. 必须由外部保证的四件事（源码核实后无新增豁免）

与早先 D11/D20 的分析一致，读完源码没有发现"其实插件也能做"的例外：

1. **文件/网络硬隔离**（D1–D3）——执行端的容器/集群策略。
2. **模型密钥、封闭路由、花费硬上限**（C1–C3）——组织级模型网关或账号配额；插件只记账、只预警。
3. **防篡改记录、隐藏测试集、可信评分**（B6、E1）——独立评测方 + 单独组织的 gated HF repo + executor 写回执 + protected branch。
4. **资源硬回收与硬截止**（B5、D4、F1）——执行端调度器。

插件对每一项都保留**对接面**：在 manifest/Issue 中声明执行环境、预算来源与证据等级，verify 按声明降级或拒绝采信。

## 3. 对五条重点要求的覆盖

| 要求 | 由哪些条目覆盖 |
|---|---|
| 1. 简单的自主性控制（Guided/Autonomous/Continuous） | A1、B2、B5、B7；无更细配置项 |
| 2. 实验与研究解耦，一切落 Issue，执行方可以是任何人 | A3、A5、B4、E1–E5、G2 |
| 3. 极强恢复能力，零上下文接手 | B1、E1、E3、E5、F2、H2 |
| 4. 文件全在 repo 目录，不进 /tmp | E1（manifest 在 repo）、G1（不建外部服务） |
| 5. GitHub 承载代码、HF/MS 承载数据与结果（open+gated） | A4、C4、E1、§2-3 |

## 4. 待定

1. **v0.2.2 代码不在本 repo**：`main` 上只有 README 和 .gitignore。从旧代码继续还是按 v0.3 重建，需要 william 定（已另行询问）。
2. **先接哪个执行端**：Pumpkin 的教训是"先接一个真实后端，验收超额拒绝/重复提交/状态查询/错误回执，再谈扩展"。建议 P4 阶段只接项目实际在用的那一个。
3. **要不要上模型网关**：不上，则第 2 节的"花费硬上限"整条不成立，Continuous 模式的预算检查只剩自觉记账。可以先软后硬。
