<p align="center">
  <img src="docs/assets/icon.png" width="84" alt="Doppio">
</p>

<h1 align="center">Doppio</h1>
<p align="center"><strong>能边听、边说、边操作的 macOS 全双工桌面助手</strong></p>
<p align="center">
  <a href="README.md">English</a> · 简体中文
</p>
<p align="center">
  <a href="#最新动态">最新动态</a> ·
  <a href="#使用演示">使用演示</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#配置-api">配置 API</a> ·
  <a href="#开启语音">开启语音</a> ·
  <a href="docs/README.md">文档</a> ·
  <a href="#路线图">路线图</a> ·
  <a href="#参与贡献">参与贡献与加入微信群</a>
</p>

<p align="center">
  <a href="https://vimeo.com/1256066666">
    <img src="https://i.vimeocdn.com/filter/overlay?src0=https%3A%2F%2Fi.vimeocdn.com%2Fvideo%2F2238682191-243244fa149332c0323db0ecc7f96d1adefb365990736958445d292998c2f09c-d_1280%3Fregion%3Dus&amp;src1=http%3A%2F%2Ff.vimeocdn.com%2Fp%2Fimages%2Fcrawler_play.png" width="100%" alt="在 Vimeo 上观看 Doppio 简介"><br>
    <strong>Doppio 简介</strong> · 1:00 · Vimeo
  </a>
</p>

Doppio 操作应用或回答问题时，也会继续听取指令。你可以让它查找按钮、标注窗口或编辑文档。它播报时，你可以直接纠正，例如 **等一下，标题保留，只改第二段。** Doppio 会停止播报，并根据当前窗口继续处理。

## 最新动态

**2026 年 12 月 21 日** · 使用非流式语音识别时，Doppio 现在会在 Mac 本地运行 [DoppioTurn v1 mini](https://huggingface.co/bigai-nlco/doppio-turn-detector-v1-mini)，判断你是否说完。包括 Silero VAD 在内，[模型下载](docs/turns.md#install-and-configure)总量约为 114 MB。

## 使用演示

<table>
  <tr>
    <td align="center" valign="top" width="33%">
      <a href="https://vimeo.com/1256067945">
        <img src="https://i.vimeocdn.com/filter/overlay?src0=https%3A%2F%2Fi.vimeocdn.com%2Fvideo%2F2238684050-708ac09405d181b14e122c7de197730533291e63c5cf1a6094453cd52f33018a-d_640%3Fregion%3Dus&amp;src1=http%3A%2F%2Ff.vimeocdn.com%2Fp%2Fimages%2Fcrawler_play.png" width="100%" alt="观看语音打断演示"><br>
        <strong>语音打断</strong> · 0:44
      </a><br>
      在回答中途改指令
    </td>
    <td align="center" valign="top" width="33%">
      <a href="https://vimeo.com/1256067915">
        <img src="https://i.vimeocdn.com/filter/overlay?src0=https%3A%2F%2Fi.vimeocdn.com%2Fvideo%2F2238684013-20dcf8e9295c7bf09b9977c07a5450b23ec7873b8431bc1d6d46f3566671fa6f-d_640%3Fregion%3Dus&amp;src1=http%3A%2F%2Ff.vimeocdn.com%2Fp%2Fimages%2Fcrawler_play.png" width="100%" alt="观看2048演示"><br>
        <strong>2048</strong> · 0:39
      </a><br>
      说出方向，移动方块
    </td>
    <td align="center" valign="top" width="33%">
      <a href="https://vimeo.com/1256067914">
        <img src="https://i.vimeocdn.com/filter/overlay?src0=https%3A%2F%2Fi.vimeocdn.com%2Fvideo%2F2238684037-0fe7e9fd6f563390e5352114b34783298a614870f5398a4c268e937aa2367881-d_640%3Fregion%3Dus&amp;src1=http%3A%2F%2Ff.vimeocdn.com%2Fp%2Fimages%2Fcrawler_play.png" width="100%" alt="观看Gmail演示"><br>
        <strong>Gmail</strong> · 1:18
      </a><br>
      用中文口述邮件
    </td>
  </tr>
  <tr>
    <td align="center" valign="top" width="33%">
      <a href="https://vimeo.com/1256067913">
        <img src="https://i.vimeocdn.com/filter/overlay?src0=https%3A%2F%2Fi.vimeocdn.com%2Fvideo%2F2238684021-9a87a38d4b06b99c53881fb274124b5d4e3d3d7e3a123b299410b2a0fe5d1cac-d_640%3Fregion%3Dus&amp;src1=http%3A%2F%2Ff.vimeocdn.com%2Fp%2Fimages%2Fcrawler_play.png" width="100%" alt="观看Excalidraw演示"><br>
        <strong>Excalidraw</strong> · 0:45
      </a><br>
      绘制图形并添加文字
    </td>
    <td align="center" valign="top" width="33%">
      <a href="https://vimeo.com/1256067912">
        <img src="https://i.vimeocdn.com/filter/overlay?src0=https%3A%2F%2Fi.vimeocdn.com%2Fvideo%2F2238684095-71e65a2fa443e815d2c92e3c9ab6860a51a48df68771a70fd69e1da876616f97-d_640%3Fregion%3Dus&amp;src1=http%3A%2F%2Ff.vimeocdn.com%2Fp%2Fimages%2Fcrawler_play.png" width="100%" alt="观看Adobe Illustrator演示"><br>
        <strong>Adobe Illustrator</strong> · 1:19
      </a><br>
      跟着屏幕标注操作
    </td>
    <td align="center" valign="top" width="33%">
      <a href="https://vimeo.com/1256067951">
        <img src="https://i.vimeocdn.com/filter/overlay?src0=https%3A%2F%2Fi.vimeocdn.com%2Fvideo%2F2238684092-69e60a123a33b5db4a38eb71a733262a1f4163ade5c0ca4df62dfe03cc2695ba-d_640%3Fregion%3Dus&amp;src1=http%3A%2F%2Ff.vimeocdn.com%2Fp%2Fimages%2Fcrawler_play.png" width="100%" alt="观看Adobe Premiere Pro演示"><br>
        <strong>Adobe Premiere Pro</strong> · 1:01
      </a><br>
      用语音控制时间线
    </td>
  </tr>
</table>

## 工作原理

**Swift 客户端**负责画面采集、音频播放、屏幕标注和桌面输入。**跨平台 Python 控制器**分别调用决策、推理、语音识别和语音合成四类 API。两个进程通过私有管道交换有明确类型的消息。

参阅[系统架构](docs/architecture.md)和[会话协议](docs/protocol.md)。

| 环节 | 系统如何处理 |
|---|---|
| 观察 | ScreenCaptureKit 每秒最多采集 20 帧。等待控制器确认上一帧时，Mac 只保留最新一帧待发送的画面。 |
| 决策 | Jev 可以直接选中可见控件。[桌面控制器](docs/backend.md#decision-recovery)等待 Jev 返回结果的时间上限为纯文本 1.4 秒、带图 2.5 秒。Terra 负责处理不确定的判断和多步规划。 |
| 执行 | Mac 在输入前核对窗口、操作目标和权限。设置文字格式前，Mac 会核实选中的文本范围。用户要求达成某个结果时，控制器会逐步检查新的画面。用户明确要求只点一次时，点击后即停止。 |
| 打断 | 播放语音时，识别仍在继续。检测到新的话语后，系统会取消待执行的操作、清空播放队列，并忽略上一轮迟到的结果。 |

## 快速开始

**建议先用键盘体验。** 你需要 macOS 14 或更高版本，以及推理和决策两个 API 的访问权限。从源码运行还需要 Xcode 16 或更高版本和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。

```sh
git clone https://github.com/bigai-nlco/Doppio.git
cd Doppio
make setup
open -e .env config/credentials.yaml
```

`make setup` 按锁文件安装 Python 依赖。两个私有配置文件只在缺失时创建，已有配置会保留。

<details>
<summary><strong>已有 Mac 版 ZIP 压缩包？</strong> 使用内置的 Python 服务</summary>

解压后把 Doppio 拖到“应用程序”并打开，按下方说明完成授权。打开 **Settings → Models**，分别点击决策、推理、语音识别和语音合成旁的 **Edit…**，填写所用服务的提供商、模型 ID、基础地址和鉴权方式。**Save & Apply** 会重新加载服务并暂停会话。应用内置 Python 运行环境，可直接填写密钥，无需创建 `.env`。直接输入的密钥以明文保存在[个人配置文件](docs/models.md#settings--models)中。下方终端命令供源码用户使用。参阅[安装与签名](docs/deployment.md)。

</details>

### 配置 API

在仓库根目录的私有文件 `.env` 中填入以下两项密钥。请保留 [`.env.example`](.env.example) 原样，勿将密钥提交到仓库。

```dotenv
DOPPIO_REASONING_KEY=
DOPPIO_DECISION_KEY=
```

打开 `config/credentials.yaml`，根据服务商提供的模型名称和 API 基础地址核对以下两段配置。保留[完整模板](config/credentials.example.yaml)中的其他部分，包括仅用键盘时暂时用不到的 `asr` 和 `tts`。

```yaml
reasoning:
  model: gpt-6.1-terra
  base_url: https://api.openai.com/v1
  key_env: DOPPIO_REASONING_KEY
  effort: low

decision:
  model: jev-1.14.0
  base_url: https://api.typesafe.ai/v1
  key_env: DOPPIO_DECISION_KEY
  images: true
```

`key_env` 对应 `.env` 里的变量名。基础地址填到 `/v1` 即可。Doppio 调用 Terra 时会自动追加 `/responses`，直连 Jev 时会追加 `/systemone`。更改配置后请重启应用。

<details>
<summary>使用网关、OpenRouter 或本地部署的 GS1 决策服务</summary>

- **推理网关**: 将 `reasoning.base_url` 设为包含必要路径前缀的 HTTPS 基础地址，使用网关提供的模型别名和密钥。网关需要支持流式 Responses 接口。
- **OpenRouter**: 将 `decision.base_url` 设为 `https://openrouter.ai/api/v1`，`model` 设为 `typesafe/jev-1.14`，`key_env` 设为 `OPENROUTER_API_KEY`。在 `.env` 中补充同名密钥。Doppio 会对这个域名使用 `/decisions` 接口。
- **本地 GS1**: 如果已部署兼容的纯文本决策服务，用下方配置替换整个 `decision` 段，并按实际情况修改端口和模型别名。Terra 仍可能收到屏幕图像。

```yaml
decision:
  model: GS1
  base_url: http://127.0.0.1:8010/v1
  images: false
```

可以通过 `DOPPIO_CONFIG` 和 `DOPPIO_ENV` 指定其他配置文件路径。详见[模型服务与鉴权](docs/models.md)。

</details>

### 运行第一条指令

```sh
make doctor && make run
```

`make doctor` 在本地检查配置。`make run` 首次运行时会构建 Mac 应用。请在 macOS 中为 Doppio 开启**辅助功能**和**屏幕与系统音频录制**权限。两项授权生效后，设置窗口会自动关闭。如需验证身份，请在 macOS 中完成。如果暂时没有语音服务，在 **Settings → General** 中关闭 **Speak**。

<p align="center">
  <img src="docs/assets/idle.png" width="252" alt="输入指令或打开麦克风">
  <img src="docs/assets/voice.png" width="252" alt="共享预览窗口时听取指令">
  <img src="docs/assets/compact.png" width="138" alt="紧凑模式">
</p>

在悬浮栏输入 **打开计算器** 并按回车，再试试 **圈出清除按钮。** 信息不足时，Doppio 会追问。启用控制后，Doppio 核实请求和目标即可替换内容、发送消息或更改账户设置，无需再次确认。只有购买、付款和需要管理员权限的系统更改才需要你用[文字或语音确认](docs/safety.md#confirming-consequential-actions)。如果只想看提示，可以关闭 **Settings → Desktop → Run routine actions**。

如果你明确要求只按一次，Doppio 执行后就会停下。如果你指定的是目标，Doppio 可以检查弹出的对话框，再判断下一步。核实结果时如果画面发生变化，Doppio 可以再检查一次，不会重复执行操作。在受支持且已聚焦的编辑器里，它可以选中指令中提到、在可见区域内只出现一次的原文，并检查格式。如果编辑器没有提供样式属性，Doppio 可以借助可见的格式按钮核实状态。如果仍然无法确认选区或格式，Doppio 会停止操作。

如果开始捕获窗口后四秒内仍未收到首帧画面，Doppio 会暂停，输入栏会保留草稿。请检查[窗口共享](docs/windows.md)，准备好后重新提交。

> [!IMPORTANT]
> 完成设置后，Doppio 会自动共享任务窗口。发出指令前请查看共享标识。访达没有打开窗口时，共享画面可能包含桌面图标。屏幕内容和指令可能会发送给模型服务商，API 调用可能产生费用。麦克风默认关闭。选择 **Pause Doppio** 可暂停共享和收音，连按两次 **Escape** 可结束会话。[隐私与控制](docs/safety.md)

## 开启语音

Doppio 使用 macOS 的默认输入和输出设备，麦克风默认关闭。新安装的应用默认使用 **Qwen3 · SGLang-Omni** 流式语音服务。识别和合成也可以分别选择[其他流式 API](docs/models.md#alternative-streaming-apis)。

### 自行部署流式语音服务

在自己的 Linux GPU 主机上[从源码安装 SGLang-Omni](docs/sglang.md)，激活其 Python 环境后，在 Doppio 源码目录下运行

```sh
python scripts/serve_speech.py --sglang-dir /path/to/sglang-omni
```

脚本会启动实时转写服务 Qwen3-ASR 和使用内置音色的 Qwen3-TTS CustomVoice。在 **Settings → Models** 中，两项本地服务均选择 **Qwen3 · SGLang-Omni** 和 **No key**。识别地址为 `ws://127.0.0.1:8000/v1`，合成地址为 `http://127.0.0.1:8001/v1`。如果 GPU 在另一台主机上，建议[用 SSH 转发两个端口](docs/sglang.md#connect-the-mac)。在确保网络安全之前，请保留默认的本机监听地址。

可用 `--host`、`--asr-port` 和 `--tts-port` 修改监听地址和端口。如需使用已获授权的参考音频，可通过 `--reference-wav` 切换到 [Base 模型](docs/sglang.md#optional-voice-reference)。流式识别由服务端检测语音起止，只有非流式识别需要[本地轮次检测器](docs/turns.md)。

<details>
<summary><strong>通过 HTTP 接入 Qwen3-ASR 和 Qwen3-TTS</strong></summary>

以下示例假设两项服务都运行在这台 Mac 上。请替换原有的 `asr` 和 `tts` 两段，并按实际部署修改模型名称和基础地址。Doppio 会自动追加 `/audio/transcriptions` 和 `/audio/speech`。若远程服务需要鉴权，请使用 HTTPS，在两段中分别将 `key_env` 设为 `DOPPIO_ASR_KEY` 和 `DOPPIO_TTS_KEY`，在 `.env` 中填写对应密钥。

```yaml
asr:
  model: Qwen/Qwen3-ASR-1.7B
  base_url: http://127.0.0.1:8000/v1
  wire: batch
  detector_root: turn
  turn_detector: doppioturn
  language: auto
  silence_ms: 200
  prewarm: true

tts:
  model: Qwen/Qwen3-TTS-12Hz-1.7B-Base
  base_url: http://127.0.0.1:8001/v1
  wire: batch
  voice: Katerina
  mandarin_voice: Cherry
  language: auto
```

服务端需要支持上述预设音色。你可以改用自己部署的音色，或使用[已获授权的参考音频](docs/voice.md)。[安装本地检测器](docs/turns.md)时，除了 Python 依赖，还会下载并校验约 114 MB 的模型文件。无需 Hugging Face 账号。

```sh
make turns
make check-turns
make probe
```

`make probe` 会实际调用四个服务。如果使用独立安装的 Mac 应用，请把 `detector_root` 改为已配置好的 `turn/` 目录的绝对路径。[非流式语音配置](docs/turns.md) · [设备检查](docs/hardware.md)

</details>

重启 Doppio，开启 **Speak** 并点击麦克风。试试 **把你的回答显示成字幕。** 趁它还在说话，接着说 **移到左上角，再放大一点。**

## 路线图

- [ ] 缩短从用户说完话到屏幕出现第一个操作结果的时间。
- [ ] 提高页面跳转、窗口移动和编辑器焦点变化后的恢复能力。
- [ ] 在更多音频设备、语言和噪声环境中验证打断与纠正。
- [ ] 发布可复现的延迟数据和完整的 OSWorld 2.1 评测结果。
- [ ] 提供已签名、经过 Apple 公证的 macOS 版本，并验证升级流程。
- [ ] 复用同一套控制器，为更多平台开发桌面客户端。

## 参与贡献

欢迎提交改进窗口定位、语音打断测试、应用集成或延迟测量的 Pull Request。

先阅读[开发指南](AGENTS.md)。用 `make test-core` 测试 Python 和 JavaScript，用 `make test-mac` 测试 Swift。用 `make test-interaction` 离线回归测试控制流程和原生输入。它会单独编译测试程序，保留已签名的应用。详见[保留已授权版本进行测试](docs/deployment.md#permission-identity-during-development)。反馈问题时，请说明应用版本、复现步骤和预期结果。请勿附上密钥、含隐私的截图或对话记录。

[Python 控制器](docs/backend.md) · [Mac 客户端](docs/interface.md) · [应用集成](docs/adapters/README.md) · [基准评测](benchmark/README.md) · [自定义头像](skills/create-avatar/SKILL.md)

<p align="center">
  <strong>加入 Doppio 开发者微信群</strong><br>
  用微信扫码入群，讨论开发想法，或找伙伴一起测试你的改动。<br>
  <a href="assets/wechat-group.jpg"><img src="assets/wechat-group.jpg" width="300" alt="微信扫码加入 Doppio 开发者群"></a>
</p>

## 许可证

Doppio 采用 [MIT 许可证](LICENSE)。改编自 Freefall 的代码保留[原许可声明](mac/Resources/Freefall-LICENSE.txt)。当前锁定的 [DoppioTurn 权重和推理代码](docs/turns.md#voice-reference-and-deployment-boundaries)均采用 Apache 2.0 许可证。
