<div align="center">
  <img src="web/assets/workbench.svg" alt="" width="74" height="74">
  <h1>comfyui自动化工作台</h1>
  <p><strong>把一部短剧从制作稿送进 ComfyUI，再按集交付成片。</strong></p>
  <p>Windows · Python 3.12 · Vue 3 · FastAPI · SQLite</p>
  <p><a href="#start">快速启动</a>　·　<a href="#first">导入示例</a>　·　<a href="#weights">安装权重</a>　·　<a href="#comfy">连接 ComfyUI</a>　·　<a href="#extras">去字幕与剪辑</a>　·　<a href="#dev">开发与测试</a></p>
</div>

这是一套在本机运行的短剧制作工具。它把剧集、角色造型、参考图、对白、镜头和每次生成的结果放在同一项目里。比如要修改第 3 集的一句台词，可以按集找到片段，核对说话人和参考素材，再重生成该段。

仓库包含 R52.3 工作台的 Python 后端、Vue 前端、预构建网页、任务后台、节点、工作流示例、Agent 和去字幕适配代码。下载源码后可以先试导入和项目管理。已附带 STTN、LaMa 与 H3 预览权重。使用前请安装对应运行环境，并按下方说明配置生成模型。

| 制作环节 | 工作台能做什么 |
| --- | --- |
| 剧本与制作稿 | 导入 TXT、MD、DOCX 或直接粘贴，按集组织。国内项目使用中文对白，海外项目使用英文对白 |
| 资产规划 | 整理人物、造型、场景和道具，建立场次关系，管理候选图与角色参考音频 |
| 分镜与提示词 | 以 10 秒为视频段编排镜头，检查对白归属、出镜人物与参考图，处理跨段动作和情绪衔接 |
| 生成与重试 | 连接本机 ComfyUI，也可配置图片和视频接口。支持 9∶16、16∶9、批量任务、暂停续跑与指定片段重生成 |
| 成片交付 | 按集选择去字幕任务，查看检测与修复进度，导出原片或优先使用去字幕成片，交接给本地剪辑 Agent |

<a id="start"></a>
## 快速启动

准备 Windows 64 位、Python 3.12 和 Git。仓库已带网页构建结果，首次启动不需要安装 Node.js。以下命令在 PowerShell 中执行。

```powershell
git clone https://github.com/wjh14452-droid/comfyui-automation-workbench.git
Set-Location .\comfyui-automation-workbench
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --timeout 90 -r requirements.txt
.\.venv\Scripts\python.exe tools\smoke_source.py
.\启动工作台.cmd
```

也可以从 GitHub 的 **Code → Download ZIP** 下载并解压，在包含 `launch.ps1` 的目录从创建虚拟环境这一步开始。以后双击 **启动工作台.cmd** 即可。

- 工作台默认访问地址为 [http://127.0.0.1:59024](http://127.0.0.1:59024)。网页、任务后台和守护进程独立运行，关闭浏览器后已排队的任务仍可继续。
- 项目和配置保存在 `data/`。默认导出目录为 `data/exports/`，去字幕副本在 `data/subtitle-exports/`。请把整个工作目录放在空间充足的本地磁盘上。
- 要用参考音频、视频校验或合并导出，把 **ffmpeg.exe** 与 **ffprobe.exe** 放进仓库根目录的 `bin/`。本机已有这两个程序时，也可在启动前把环境变量 `R52_FFMPEG_BIN` 设为它们所在的同一目录。
- 密钥在本机的 **设置** 页面填写。请勿公开 `data/`、本地配置、签名证书、个人素材或含有密钥的请求记录。服务仅供本机访问。

<a id="first"></a>
## 第一次使用

1. 选择 **新建项目**，填入项目名称，选择 **国内项目** 和 **制作稿**。
2. 粘贴下面的短例子，选择 **仅导入**。先确认第 1 集能够识别，这一步不需要配置模型。

```text
第1集
1-1 车站 日 外
△ 风吹起站台上的纸飞机。
小林：下一班车快到了。
```

3. 准备正式制作稿时，可从新建项目窗口下载标准模板。在 **设置 → 文本接口** 填写服务地址、模型和密钥，测试后保存。
4. 选择 **导入并分析全剧** 可以开始资产规划、场次绑定、分镜和提示词流程。这一步只启动文本分析。接口测试、分析和重试可能产生费用，请先核对服务商计费与额度。
5. 选好人物造型图和参考音频后，再选择视频段入队。先检查一段的画幅、对白和参考图，再扩大批次。

<a id="weights"></a>
## 安装模型权重

双击仓库根目录的 **安装模型权重.cmd**，选择要安装的模块。工具会读取本机工作台保存的 ComfyUI 路径，也能手动指定包含 `main.py` 的目录。已有文件会先校验，正确的直接复用，同名不同内容的保留原样。中断后再次执行即可续传。

| 选项 | 文件数 | 所选权重合计 | 来源 |
| --- | ---: | ---: | --- |
| 公开组件 | 5 | 10.21 GB | 源码内含 STTN、LaMa、Kijai 预览权重，GitHub Release 提供 8B 文本编码器和 3D 放大器 |
| 生图 | 3 | 17.28 GB | Qwen Image 2.1 主模型、VAE、8B 文本编码器 |
| 视频 | 7 | 69.65 GB | MiniMax H3、32B 文本编码器、音频和视频 VAE、加速 LoRA、预览与放大模型 |
| 去字幕 | 2 | 0.16 GB | 校验随源码附带的 STTN 和 LaMa |
| 全部 | 12 | 87.09 GB | 覆盖上述各组，重复文件只计一次 |

[模型附件](https://github.com/wjh14452-droid/comfyui-automation-workbench/releases/tag/weights-v1) · [来源与许可](weights/NOTICE.md) · [下载版本与 SHA-256](weights/catalog.json)

GitHub 附件中的编码器分成 5 卷，工具会自动按顺序写入、逐卷校验并检查整文件。手动下载时请勿把单个分卷当作完整模型。若 GitHub 附件访问较慢，命令行加入 `--upstream` 可从对应模型发布方下载完整文件。

**授权范围**　生图和视频选项还需要从上游获取 7 个权重。[Qwen 研究许可](https://huggingface.co/Qwen/Qwen-Image-2.1/blob/main/LICENSE) 限非商业研究或评估，商用需另行授权。[MiniMax H3 社区许可](https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/main/LICENSE) 有地区和使用限制。请核对 [LoRA 来源](https://huggingface.co/Kijai/MiniMax-H3_comfy) 和相关条款，确认适用于自己的使用情形后再下载。

```powershell
# 使用本机实际的 ComfyUI 根目录
$comfy = Read-Host "ComfyUI 目录"
.\.venv\Scripts\python.exe tools\model_weights.py --comfy $comfy --group public
.\.venv\Scripts\python.exe tools\model_weights.py --comfy $comfy --group all --check
```

`--check` 只做本地核对。已具备相应授权的自动化任务可选 `--group image`、`--group video` 或 `--group all` 并传入 `--authorized`。安装工具不运行模型，也不提交生成任务。权重安装完毕后，刷新 ComfyUI 模型列表，并在工作台配置工作流。

<a id="comfy"></a>
## 连接 ComfyUI

准备好能独立运行的 ComfyUI、工作流依赖的自定义节点和模型。工作台也支持连接已经在运行的服务。

| 设置位置 | 填写内容 |
| --- | --- |
| **本地生成服务** | 如果由工作台启动专用实例，填写 ComfyUI 目录和 Python 程序路径，按需填写模型路径配置。专用端口默认 `59188` |
| **图片与视频接口** | 选择本地 ComfyUI 工作流，填写实际服务地址、模型、工作流 JSON 和节点绑定 JSON |
| **资产图片服务** | [本地工作流示例](addons/h3_tail/本地工作流.json) 中 `kind=image` 的一项演示 Qwen Image 2.1 |
| **视频服务** | 同一文件中 `kind=video` 的一项演示 MiniMax H3。可对照 [基础图](addons/h3_tail/H3基础_API.json) 与 [尾帧引导图](addons/h3_tail/H3上一段尾帧接首帧_9x16_API.json) |

示例文件是配置数组。分别把选中项的 `workflow` 和 `bindings` 对象填进对应输入框。替换示例中的模型文件名，保证节点编号、输入字段和本机工作流一致。自行启动 ComfyUI 时，请按需加载 [H3 节点配置](backend/h3_staged/nodes.yaml)。[尾帧接续说明](addons/h3_tail/说明.md) 介绍了适用镜头和参考帧来源。

现代国内项目的安保造型优先使用已确认的人物图。需要服装母图兜底时，请将有权使用的 PNG 放在 `backend/policies/modern-cn-duty-wardrobe.png`，然后重启工作台。该图片只存放在本地。

<a id="extras"></a>
## 去字幕与剪辑

<details>
<summary><strong>安装可选的 STTN 去字幕环境</strong></summary>

工作台内置检测、批量调度和逐集导出代码。要运行连续帧修复，请准备独立的 Python 环境。

```powershell
py -3.12 -m venv addons\subtitles\runtime
$subtitlePython = ".\addons\subtitles\runtime\Scripts\python.exe"
& $subtitlePython -m pip install -r addons\subtitles\requirements.txt
& $subtitlePython -m pip install torch torchvision
```

按本机 CPU 或 CUDA 环境选择配套的 PyTorch 和 torchvision。[去字幕权重目录](addons/subtitles/models) 已包含 STTN 和 LaMa。环境装好后重新启动工作台即可。另有配套安装目录时，可复制 [配置示例](tools/sttn-local.example.json) 为 `tools/sttn-local.json`，把 `directory` 改为本地安装路径。

**去字幕_STTN_CPU.cmd** 和 **去字幕_STTN_GPU.cmd** 是独立入口。工作台内可以逐集选择任务。默认优先使用匹配的去字幕结果，检测确认无字幕的集使用原片。也可主动选择只导出原片。

</details>

<details>
<summary><strong>项目 Agent 与独立剪辑 Agent</strong></summary>

项目 Agent 可用于工作台内的辅助处理。使用默认数据目录时，单独安装它的环境。

```powershell
py -3.12 -m venv data\workbench\project-agent\python
.\data\workbench\project-agent\python\Scripts\python.exe -m pip install -r agent_isolated_ui\requirements.txt
```

独立剪辑入口会检测本机 Codex CLI。打开 **自动剪辑**，选择成片，在设置中管理剪辑 Skill，或复制所选集数的命令交给本机 Agent。可先查看 [默认剪辑 Skill](backend/policies/r52-auto-edit/SKILL.md)。

```powershell
.\r52-edit.cmd --help
.\r52-edit.cmd prepare --project "示例项目" --episodes 1-3
```

将示例项目名替换成自己的项目名或编号。`prepare` 返回素材、当前 Skill 和时间表样例。通过 `render` 提交时间表后，工作台会单独输出剪辑成片，保留原始素材。

</details>

<a id="dev"></a>
## 开发与测试

| 目录 | 主要内容 |
| --- | --- |
| [backend](backend) | FastAPI 服务、SQLite 项目库、文本与媒体队列、视频导出 |
| [backend/vendor/core](backend/vendor/core) | 剧本、资产、场次、对白和分镜规则 |
| [frontend](frontend) / [web](web) | Vue 3 与 TypeScript 源码、当前网页构建结果 |
| [backend/h3_staged](backend/h3_staged) / [addons](addons) | H3 分阶段执行、自定义节点、示例工作流与去字幕组件 |
| [agent_isolated_ui](agent_isolated_ui) / [tools](tools) | 项目 Agent、剪辑 CLI、进程管理、打包与验证工具 |
| [tests](tests) | 文本规则、队列、字幕和媒体流程测试 |

修改前端时，使用 Node.js 24 和 pnpm，在仓库根目录运行以下命令。构建会检查前后端版本标识并发布到 `web/`。

```powershell
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend run build
node --test frontend/tests/subtitle-progress.mjs
.\.venv\Scripts\python.exe tools\smoke_source.py
```

[启动自检](tools/smoke_source.py) 使用临时项目和随机本地端口，检查网页、后台、制作稿导入和空队列。它不访问生成服务。图像质量、语音对齐、视频连贯性和 GPU 性能仍需要在配置好模型后用自己的素材验证。

仓库提供源码和运行示例。随附权重的来源与许可见 [模型声明](weights/NOTICE.md)。Python 环境、FFmpeg、ComfyUI、业务项目和私密凭据由使用者自行准备。第三方组件请遵循各自许可，随附的 STTN 代码保留[原许可](addons/subtitles/third_party/STTN/LICENSE)。
