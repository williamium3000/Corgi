# AutoResearch

**一个研究入口，四种可独立使用的能力。** 在 Claude Code 或 Codex 中进行文献调研、设计对照、交接实验、整理证据和独立复核。合作者只用 GitHub 和项目原有的产物平台也能参与。

0.2.2 是可本地安装的 Claude Code 原生插件，也提供 Codex 插件清单。典型场景是一个 Agent 写代码，外部团队跑实验，另一个 Agent 在全新 checkout 接手。默认 Guided 模式，实验归外部团队。没有常驻服务、自动发帖或 GPU 提交。

读源码可以先看 [research](plugins/autoresearch/skills/research/SKILL.md)，它按需要读取 [memory](plugins/autoresearch/skills/memory/SKILL.md)、[experiment](plugins/autoresearch/skills/experiment/SKILL.md) 和 [verify](plugins/autoresearch/skills/verify/SKILL.md)。[Hook 配置](plugins/autoresearch/hooks/claude.json) 注册两个会话事件，[claude_hook.py](plugins/autoresearch/scripts/claude_hook.py) 提供只读提示。[ar.py](plugins/autoresearch/scripts/ar.py) 处理可复查的本地操作。研究循环由当前宿主模型推进。

## 先试一次离线交接

在解压后的项目根目录运行。需要 Git、Python 3.10+ 和 Linux 或 macOS。基础功能只用 Python 标准库，无需模型、GitHub 账号或 GPU。

```bash
python3 examples/demo.py
AR="$PWD/plugins/autoresearch/scripts/ar.py"
DEMO="$PWD/.research-local/demo/fresh"
python3 "$AR" --root "$DEMO" resume
python3 "$AR" --root "$DEMO" search OOM --full
python3 "$AR" --root "$DEMO" compare --issue 37 --markdown
python3 "$AR" --root "$DEMO" handoff 37
```

演示创建两个独立的本地 Git checkout，导入合成 Issue、PR、行内评审与四次尝试，提交后重新克隆。第二个 checkout 应看到成功两次、失败一次、外部补跑一次，两个有效 seed 均值为 74。展示用地址和分数均为虚构数据。重复演示请传入新的目录名，例如 `python3 examples/demo.py .research-local/demo2`。现有目录不会被覆盖。

## 以原生插件安装

将整个目录保存在固定位置，保留隐藏清单。在包含本 README 的根目录，选择你使用的宿主。安装后打开目标研究仓库的新会话。

**Claude Code**

```bash
claude plugin install autoresearch --marketplace "$PWD"
claude plugin details autoresearch@research-tools
```

仅试用一次也可以从目标项目运行 `claude --plugin-dir /absolute/path/to/autoresearch/plugins/autoresearch`。

**Codex CLI**

```bash
codex plugin marketplace add "$PWD"
codex plugin add autoresearch@research-tools
codex plugin list -m research-tools --json
```

启用插件后，直接用自然语言描述任务即可。Claude Code 会看到可用 Skill 的名称和描述，模型选中时才加载正文。是否选中取决于当前任务、上下文与权限。想指定入口时，可以在 Claude Code 输入 `/autoresearch:research`，或在 Codex 中从 Skills 选择 `autoresearch:research`。无需按顺序调用四项。

如果已从本地 marketplace 安装 0.2.1，先保留自定义改动，将原 marketplace 路径中的插件源更新到 0.2.2。Claude Code 运行 `claude plugin update autoresearch@research-tools` 后重启。Codex CLI 运行 `codex plugin add autoresearch@research-tools` 后开启新会话。两种方式均在隔离的本地配置中实测。研究仓库和插件分发目录请分开保留。

在完成初始化的项目里，Claude Code 的 SessionStart 会提供模式、暂停状态、执行人约束和恢复入口。Stop 会检查交接文件、索引和中断标记，发现问题时提示。两个 Hook 都不联网、不读会话记录、不写项目，也不强制阻止操作。Codex 通过 AGENTS.md 和共享入口恢复。研究判断和协作由宿主模型完成。

> 继续检查组合降质是否在相同视觉 token 预算下有效。所有训练和补跑交给外部团队。先读 #37 的最新评论，告诉我证据缺口，准备下一个最小对照。

| 入口 | 适合的请求 |
|---|---|
| research | 调研已有证据，提出下一项值得做的实验。按任务动态分工 |
| experiment | 把 #37 准备到别人能运行，记录回复，比较不同 seed |
| memory | 接手一份新克隆，找到之前放弃某方法的原因与代码版本 |
| verify | 检查结论是否由证据支持，识别不公平比较，核验独立回执 |

## 在已有项目上开始

可由 Agent 执行。下面保留手工命令方便审阅。在插件目录定义 AR 后切换到目标研究 Git 仓库。

```bash
AR="$PWD/plugins/autoresearch/scripts/ar.py"
cd /path/to/your/research-repo
python3 "$AR" init --mode guided --executor external
# Review the preview, then apply.
python3 "$AR" init --mode guided --executor external --apply
python3 "$AR" sync --offline
python3 "$AR" resume
git diff
git status --short
```

初始化将补充项目指令、首页、研究发现、索引和忽略规则。已有同名文档会保留。默认脚本使用 research/。项目首页有三行协作偏好。Mode 可选 guided、autonomous、continuous，分别表示关键决策先问、完成约定任务后交接、在授权与预算内继续下一轮。Executor 可选 external、local。Paused 可选 yes、no。偏好不能授予权限或取消已提交的作业。

从 0.1 升级时保留旧项目，先检查本地改动，再运行 `sync --offline` 和 `check --git`。旧记录默认按训练处理。若实际为纯评测，请根据原始证据通过评审修正 task，涉及已签名记录需重新取得独立回执。检查同一执行人是否曾给多个尝试填写同一个作业号。大规模项目优先批量导入。

从 0.2.0 升级时，先在原分支处理遗留的中断写入。新版本会检查命令中显式整数 `--seed` 是否与记录一致。若发现历史冲突，请按原始日志核实，保留修正依据。新版本还会检查 Git 忽略的交接文件。人工确认哪些应共享，避免误公开私有资料。

如果 `check --git` 报告检出不完整，请检查稀疏检出范围、本地删除和未处理的 Git 冲突。先核对原始记录，再用 `sync --offline` 重建派生索引。插件不会自动解决原始数据冲突或暂存 Git 变更。

### 从 GitHub 取证

需要有仓库读取权限的 gh CLI。优先按编号同步。完整同步对讨论量大的仓库会发起较多 API 请求。

```bash
python3 "$AR" sync --repo OWNER/REPO --issue 37
python3 "$AR" sync --repo OWNER/REPO
python3 "$AR" search "baseline" --full
python3 "$AR" check --git
```

Issue 是人和 Agent 交接的地方。[实验模板](plugins/autoresearch/templates/issue.md) 包含复现所需信息。原始讨论、PR、Review 和分支快照进入 research/archive/，索引可离线重建。发布前检查敏感内容和可见性。在其他机器接手前需将可共享的记录实际推送到远端。

### 记录一次运行

参考 [运行清单](plugins/autoresearch/templates/run.json)，用实验真实版本替换所有演示值。合作者可以只回帖，由 Agent 整理。纯评测需指定 `task=evaluation` 并固定 eval_log 与 results。训练还需固定 checkpoint 和 train_log。缺证据的成功记录会保留，暂不纳入统计。record 同步刷新本地索引。

```bash
python3 "$AR" record .research-local/attempt.json
python3 "$AR" artifacts --issue 37
python3 "$AR" compare --issue 37 --markdown
python3 "$AR" handoff 37
python3 "$AR" check --git
```

GitHub 保存源码、配置、脚本、文档和清单。HF 或 ModelScope 保存数据、权重、原始结果和日志。项目可以跨组织引用。获得分享授权时，HF 优先使用公开可发现、下载需人工审批的仓库。先核实访问控制再上传，无法确认就保留私有。隐藏评测集单独管理。凭证和私密答案不能出现在共享文件中。W&B 或 TensorBoard 链接可供追踪。

## 验证与限制

- [完整操作说明](plugins/autoresearch/OPERATIONS.md) 覆盖命令、状态转换、重复提交、统计、回执和恢复。
- [验收说明](docs/acceptance.md) 列出可以重复的本地检查和需要真实环境的下一步。
- Continuous 由活跃 Agent 在授权内推进。wake 只做当前 checkout 的通知去重，不会唤醒已关闭的模型进程。需要无人值守时请接已有的调度器。
- 可选 OpenSSL 验证独立评测方对实际记录的签名。隔离隐藏集、预算限制、跨机器防重与可信评分由独立后端负责。
- 写入中断后先用 `repair` 预览，核实本地暂存内容和来源后用 `repair --apply` 补齐。冲突时保留合作者修改，手工核对。
- 工具不部署远端服务、不创建 Docker 容器、不公开发布项目或数据。使用前按项目规则审阅改动。

## 开发测试

```bash
python3 -m unittest discover -s tests -v
python3 tests/scale.py
python3 tests/native_claude.py /absolute/path/to/claude
```

规模测试在项目内的忽略目录中生成合成数据，结束后清理。原生集成测试用隔离配置安装插件，通过本机模拟模型接口检查命令展开和 Hook 事件。测试无需在线账号。独立签名测试需要 OpenSSL。
