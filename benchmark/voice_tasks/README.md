# macOS 语音任务回测

[完整任务定义](../../docs/macos-voice-regressions.md)列出验收目标。这里的 25 个编号是可执行的入口，编号和评分器只存在于测试侧。各项证据强度不同。

|入口|执行与验收|尚需实机验证|
|---|---|---|
|M01–M02|动态应用清单、不同名称、歧义拒绝和目标键|本机任意安装包的实际启动、重新激活、PID 和可输入窗口|
|M03–M07、M09|真实 Swift 文件操作，独立核对临时目录、类型、内容、文档结构、移动与恢复后的文件身份|真实 Finder 选区、打开文档的应用界面和系统废纸篓。测试使用临时回收目录|
|M08、M10、M11|隔离浏览器记录拖动轨迹、下载文件字节、关闭的页面和保留的表单|跨窗口 Finder 拖放、真实下载目录、带未保存提示的窗口及应用退出|
|B01–B02|遮挡和屏外候选、嵌套列表、滚动位移、点击时可见性和最终落地地址|跨显示器、虚拟列表和网络加载下的原生 AX 扫描|
|B03–B05|复用查询与连续点击任务，独立核对字段、提交、页面回读、标签数量、之前的滚动和表单状态|原生标签组和多窗口焦点变化|
|B06|单次请求从隔离搜索页滚动进入实际在线游戏、仅开始一局。禁止代玩|自主授权由 E02 和 browser_use 另测|
|A01–A03|单独签名的进程启动一次性 Blender，以原生输入测试选中、几何变换和多部件组合，独立读取场景|需要登录且解锁。锁屏、无权限、缺观察器或无法确认前台的运行均记为阻塞。简化的几何关系无法证明任意复杂建模能力|
|A04|隔离浏览器画布的真实拖动、落点和撤销|其他原生编辑器的工具、模式和导出|
|E01|单次目标的搜索、滚动及连续点击，记录每条回执所属的调用。受控慢尾与断流见 `tests/common_tasks_session.py`|真实服务是否在第一步投递时仍在生成，须另看重叠计数|
|E02|每步看新画面，统计至少 20 次有效变化、间隔、得分和接管后的输入。门槛 p50 小于 800 ms，p95 小于 1500 ms|单局提前结束也保留所有已测间隔。并发测试可能影响网络时延|
|E03–E04|十种插话意图与四种故障回放，检查已发送、未发送和未知结果|真实语音回声、扬声器暂停与恢复另做实测|

## 运行

`make setup` 后先执行 `make test-voice` 编译隔离文件执行器并运行单测。完整离线检查还包括 `make test test-protocol test-common-session test-common-controller app-interaction`。以下命令需在有独立桌面和已安装签名的 Mac 上执行。候选包和目标路径均须空闲，已有候选包请保留。正常 Live 构建不会装入场景观察脚本。

```sh
.venv/bin/python -m benchmark.voice_tasks --list
bash benchmark/live_audio/build.sh --candidate --scene-check
mv -n '.build/Doppio Live.candidate' '.build/Doppio Scene Check.app'
export DOPPIO_CHECK_APP="$PWD/.build/Doppio Scene Check.app"
make live-voice-tasks
.venv/bin/python -m benchmark.voice_tasks --live --tasks B01 B02 --runs 3
.venv/bin/python -m benchmark.common_tasks --live --browser-use --runs 1
.venv/bin/python -m benchmark.app_interaction --live
```

Live 会调用配置的 API 并产生费用。B01 和 B02 的三轮会改变视口和目标距离。其他任务的重复运行不保证三种不同布局。网页场景使用隔离浏览器，联网游戏只放行测试站点。任务以已提交的合成文本进入语音控制器。另用 `make live speech` 测 API 合成和识别，使用 `make live-mac live-edit` 检查桥接与临时编辑器。远端浏览器麦克风到本机的实际回路需要单独配对。

每项输出一行 JSON。分析时保留每次运行的结果，分别统计任务、未运行的后续步骤、阻塞和性能。仅在受保护的本机目录保存诊断。不要将路径、画面、语音、用户文本、模型正文或凭据加入报告。

原生场景通过有大小和时限约束的非阻塞管道分块读回。每步的 `inputs` 记录宿主收到的操作类别、是否得到读回，以及变化的属性名。`readback: false` 表示缺少独立结果，不能推断未投递。`changed: []` 表示已读回且被观测属性未变化。`scene_errors` 列出未达到的场景条件。应用专项的进程内事件和签名宿主的原生投递分开计分。
