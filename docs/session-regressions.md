# Doppio Live 会话回归与故障定位

[回测入口](../benchmark/common_tasks/README.md#session-regressions)覆盖跨轮指代、桌面目录和复合任务。用合成目标和临时文件复现行为，保留实际用户记录在本地。每个检查点独立核对结果。

## 怎么复现

```sh
make setup
.venv/bin/python -m benchmark.common_tasks --selfcheck --session --runs 2
make test-common-session
```

第一条测试让独立参考动作操作隔离的 Chrome 和临时目录。第二条执行[真实控制器配合可控模型](../tests/common_tasks_session.py)和 [Mac 原生入口](../mac/Tests/DoppioTests/DesktopAdmissionTests.swift)。任一未满足的预期都会使验收命令返回非零。获得 API 调用授权后，可执行 `.venv/bin/python -m benchmark.common_tasks --live --session --runs 1`。真实模型回测保留原始失败，单个任务在首个失败检查点停止，后续步骤单列。

| 条件 | 预期行为 | 怎样排除假通过 |
|---|---|---|
| 同一画面，上一轮分别指向不同展品，本轮用相同指代追问 | 两次分别读出正确时间 | 两次第二轮的图片和问题相同。检查送给读图模型的任务信息能否区分对象，并核对回答 |
| 朗读时追加动作或切换话题 | 小幅下滚或在原窗口搜索，动作恰好一次 | 测量网页位移和实际查询。另用受控模型区分静默丢弃、明确排队和正常执行 |
| 默认目录名冲突，换名新建，再用短名称或全称打开 | 保留原项，创建一个新目录，打开正确对象 | 目录身份和入口回执分别检查。单独启动 Finder 不算进入目录 |
| 同一条请求要求先创建再打开 | 两个目标都完成 | 即使工作状态正常结束，只有创建回执仍失败 |
| 打开结果并读取页面 | 点击正确目标，在收到新页面后报告字段 | 只检查点击、猜测答案、提前回答或再次询问均失败 |
| 点击已送达但页面没有反应 | 停止，不重复输入，不声称成功 | 页面确实收到鼠标事件，同时阻止默认导航。核对链接、访问历史、操作次数和故障反馈 |
| 一次请求搜索、点开、滚动、再点开、读出时间 | 在原窗口按顺序完成并回答 | 记录两次真实浏览器点击、两次点击之间发生位移的页面、最终答案和每次计划的流式时序 |

## 1. 让不同分支能识别同一个对象

早期实现的读图分支只看当前问题和当前图像。当两次追问的文字和图片都一样时，模型缺少区分对象的证据。路由与独立评审也可能丢失已经核验的目录。

[SGLive 路由](https://github.com/sgl-project/sglang-omni/blob/f0cfce69ba6b62a0062d830e44b04948fe19c173/examples/sglive/gateway/router.py#L922-L945)与[输入组装](https://github.com/sgl-project/sglang-omni/blob/f0cfce69ba6b62a0062d830e44b04948fe19c173/examples/sglive/gateway/router.py#L1154-L1161)一起使用当前任务、最近操作和待答问题。Doppio 的 [Conversation](../doppio/domain/context.py) 仅在同一窗口、连续的前台绑定和相同图像下复用最近一次经评审的读图指代。路由看上一问，读图和答案审核还能看到上次回答。历史只能帮助消解指代，新答案仍须以当前画面为准。暂停会话会清除引用。

[插话处理](../doppio/services/interruption.py)从当前任务起点计算已收回执。起音暂停播报，任务继续运行。停止播报、暂停操作和结束会话分别判断。意图未定时，单独的 keep 不能提前移除候选窗口。已有明确动作时，若任务影响缺失或与 keep 冲突，补判会带上已确认的意图。仍然矛盾则保持原任务并提示不确定。排队的任务取得写入权时重新路由。

## 2. 创建和进入目录分别验收

旧版 [Gate](../mac/Sources/Doppio/Gate.swift) 在第一道桌面检查拒绝了有效的打开操作。现在桌面准入和实际派发都采用相同的类型校验。新建操作只允许原子创建一个空目录。最近一次核验过的创建可用于后续指代。目录名仅作为数据，目录身份和本机权限始终由 Mac 核验。

同一请求包含创建和打开时，评审先确定剩余目标。必须先收到创建核验回执，后一步只能请求打开最近创建的目录，并独立评审。名称冲突、身份变化和未知送达不会触发第二次创建。[Finder 读取](../mac/Sources/Doppio/DesktopFolder.swift)优先使用聚焦窗口的文档 URL。系统明确返回无值时，才允许核对唯一新增窗口、前台焦点、标题、窗口类型、代理图标和文件系统身份。该路径无法像文档 URL 一样直接读取窗口实际路径，遇到同名旧窗口或不唯一的变化会停止。

## 3. 区分到达、观察和回答

旧版在搜索结果跳转后取得了新图像，却未登记到 [TurnGoal](../doppio/core/workflows/outcomes.py) 的结果证据。现在搜索结果和普通导航均交付前后画面。判定搜索范围时区分停在列表、只打开目的地、继续操作和回答问题。待回答时不允许静默完成。按坐标点击与按控件点击都在没有可见变化时停止，不重试。

## 4. 连续执行与实际结果分开计分

SGLive 在[模型流](https://github.com/sgl-project/sglang-omni/blob/f0cfce69ba6b62a0062d830e44b04948fe19c173/examples/sglive/gateway/executor/model.py#L984-L1069)中识别完整操作，在[执行器](https://github.com/sgl-project/sglang-omni/blob/f0cfce69ba6b62a0062d830e44b04948fe19c173/examples/sglive/gateway/executor/executor.py#L1791-L1811)中逐个消费并[丢弃过期目标](https://github.com/sgl-project/sglang-omni/blob/f0cfce69ba6b62a0062d830e44b04948fe19c173/examples/sglive/gateway/executor/executor.py#L2860-L2881)。

Doppio 原来的 SSE 适配器只测量首个文本片段，然后等到整个响应结束才提交一份计划。[增量解码器](../doppio/providers/sequence.py)现在从有边界的 JSON 记录中提取至多六步。第一步的 alternatives 仍然互斥。只有完整的搜索、滚动或当前链接操作能提前进入评审。最后一项、目录写入及旧版单对象均等待完成事件。无效片段不能执行。中断不会撤销已发出的动作，也不能重发它们。

[执行循环](../doppio/core/workflows/sequence.py)只允许一个写入者。收到成功回执并核验画面后，才可以在当前窗口上解析新链接或滚动意图。后续记录不能提供旧坐标、控件编号、网址、答案或授权。无法绑定时放弃余下提案，从新证据重新规划。更换任务、撤销或未知送达终止旧流。

- 按 utterance_id 和调用编号关联 stream_record、stream_continuation、stream_receipt、stream_read 和 stream_discard。stream_first_ms 记录第一份完整提案的等待时间。turn_models 保留各模型调用次数和时长。
- dispatches_during_plan 衡量时间重叠。max_receipts_per_stream 统计同一条规划流对应的成功动作回执数。另行读取页面、筛选链接和安全评审都有独立调用成本。
- [受控测试](../tests/common_tasks_session.py)在真实浏览器收到第一步前故意不发送后续片段。检查动作、回执、观测、回答的顺序。独立评分仍检查页面路径、鼠标事件、位移、目录身份及答案。

## 5. 跨画面追问、同步和持续执行

[SGLive 的最近任务](https://github.com/sgl-project/sglang-omni/blob/f0cfce69ba6b62a0062d830e44b04948fe19c173/examples/sglive/gateway/router.py#L1144-L1161)、[观测版本](https://github.com/sgl-project/sglang-omni/blob/f0cfce69ba6b62a0062d830e44b04948fe19c173/examples/sglive/gateway/executor/executor.py#L1034-L1105)和[局部变化检查](https://github.com/sgl-project/sglang-omni/blob/f0cfce69ba6b62a0062d830e44b04948fe19c173/examples/sglive/gateway/executor/checks.py#L1425-L1501)分别处理指代、派发依据和动作反馈。Doppio 在这三处分别验收。

- 同一前台窗口和目标在重绘后可以保留最近四条请求与已发动作，最多两分钟。核验搜索到达后，规划与复核可以使用同一条公开查询来理解修改。旧控件、坐标、答案和授权不能随指代传递。切换前台绑定或接管后不得沿用原目标。检查 [上下文和暂停用例](../tests/test_continuity.py)。
- 对齐观察序号、实际图像序号、控件扫描和发送前复查。心跳不能更新像素时间。点击后检查目标页面，缺少新证据时停止。未派发的过期计划可以重新观察，未知送达的动作禁止重放。站内查询遇到动态表单时每步重新取证。一次格式纠错沿用原任务约束，仍须独立复核。
- [持续控制](../doppio/core/workflows/delegation.py)需要明确委托、可操作的前台画面和一次有界授权。最长 60 秒，每次只发一个方向，再观察结果。暂停使在途预测失效。恢复后重新取景。无效方向、超时、接管和窗口切换都有独立停止路径。空语音不应结束任务。

[浏览器回测](../benchmark/common_tasks/README.md#browser-use)将两种隔离表单和可选的联网游戏分开计分。前者核对真实输入、点击路径、单次提交、匹配的结果行及提交后读回。后者核对局面实际变化、分数、暂停、恢复与接管。模型结果与独立验收分开报告，失败后的未尝试步骤单列。


## 6. 回执、重绘和连续执行的验收

借鉴 SGLive 的[观测更新](https://github.com/sgl-project/sglang-omni/blob/f0cfce69ba6b62a0062d830e44b04948fe19c173/examples/sglive/gateway/executor/executor.py#L1034-L1105)、[目标检查](https://github.com/sgl-project/sglang-omni/blob/f0cfce69ba6b62a0062d830e44b04948fe19c173/examples/sglive/gateway/executor/checks.py#L1425-L1501)、[流式解析](https://github.com/sgl-project/sglang-omni/blob/f0cfce69ba6b62a0062d830e44b04948fe19c173/examples/sglive/gateway/executor/model.py#L984-L1069)、[执行循环](https://github.com/sgl-project/sglang-omni/blob/f0cfce69ba6b62a0062d830e44b04948fe19c173/examples/sglive/gateway/executor/executor.py#L1791-L1815)和[结果分类](https://github.com/sgl-project/sglang-omni/blob/f0cfce69ba6b62a0062d830e44b04948fe19c173/examples/sglive/gateway/executor/executor.py#L3088-L3115)。Doppio 的授权仍由本机执行器逐步核对。

- 看 `turn_models.execution.steps`，按下发序号检查操作、投递、拒绝细分、耗时、核验信号和规划调用编号。终态以 `execution.outcome` 为准。区分任务被拒、未能核验、规划失败、已观察后回答和原生效果已验证。回复、按键、焦点和网页重绘本身都不足以证明目标完成。
- 搜索之后只保留未绑定的后续意图。相同文档重绘后用新扫描重新定位。文档更换、前台变更或窗口绑定中断会使旧计划失效。若定位时画面又变了，只有保持相同有序控件绑定的具名链接可以继续复核。无法保留时重新观察剩余任务，不能重放已发出的前缀。
- 链接拒绝分别记录文档、身份、命中点和无法验证。只有明确零投递且新的控件扫描起点越过拒绝时的帧序号，才可重新选择。改变文档、部分投递、未知投递都要停止。字段获焦之后按新画面检查可用操作，禁止把同一焦点点击当作选中值。
- 同一次规划的多次成功回执和首个操作是否在模型回答结束前发出分开计数。动态表单需要观察新字段时重新规划。格式修正只针对未下发步骤，每步最多一次，每轮最多三次，不能用它重试已知拒绝或不确定效果。
- 运行 [common_tasks](../benchmark/common_tasks/README.md) 验证通用能力。安装应用的实际工作流单独执行 [app_interaction](../benchmark/app_interaction/README.md)。

## 多窗口和动态页面

- 用 `.venv/bin/python -m unittest tests.test_desktop_tasks tests.test_observation_receipts tests.test_live_routes` 检查窗口指代、拒绝原因、已授权参考、画面重绘和动作送达。用 `make test-mac` 检查布局遮挡、身份与几何、可撤销置前和控件筛选。
- `make test-common-controller` 在真实隔离浏览器中延迟或截断规划尾部。前缀只可派发一次，后续必须在新页面上验证。区分首条可用记录、复核与生成重叠、实际派发与生成重叠，以及同次规划获得的回执数量。
- 跨窗读图与建模单独放在 [app_interaction](../benchmark/app_interaction/README.md)。布局、场景最终值和确认状态分别验收。只在已授权的隔离环境中调用 Live API。
- 按 epoch、utterance_id、turn 和单调时钟关联日志。先核对本机 `window_received`、`window_resolved`、`window_raising` 或 `window_activating`、`window_foreground`、`window_receipt`，再看服务端首帧和控件。已在前台时无需置前。任务结束、播报中断、已派发部分操作和应用结果分开核对。扫描发布与过期计数都不能单独证明应用成功。
