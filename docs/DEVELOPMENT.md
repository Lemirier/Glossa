# Glossa 开发与配置参考

[返回新手指南](../README.md) · [运行前准备](#运行前准备) · [本地 Qwen4](#本地-qwen4) · [第四态](#第四态) · [模型配置](#模型配置) · [接口测试](#接口测试) · [自动化测试](#自动化测试)

本文记录桌面端、后端和模型的实现与配置。下文的路径和命令均相对于项目根目录，修改模型配置后请重启 Glossa。设置了 `GLOSSA_DATA_DIR` 时，运行时和权重路径中的 `data/` 替换为设置的数据目录。

## 模块结构

- `main.py` 提供 FastAPI 本机接口。`model_router.py` 把聊天与识图请求交给配置的本地/远端推理引擎。`openai_responses.py` 与 `openai_credentials.py` 负责第四态远端请求与本机加密凭据读取。
- `identity.py`：Glossa 的显示名、产品称呼、窗口标题和健康状态标识；其他模块从这里读取统一身份。
- `data_paths.py`：私有数据目录（历史、记忆、日志、token）的唯一解析入口，支持 `GLOSSA_DATA_DIR` 重定向。
- `conversation_context.py` 与 `rolling_context.py` 管理会话内的当前目标、纠正、资料节选与滚动摘要检查点。
- `operation_policy.py` 记录用户明确限制的操作，供工具选择、权限申请和实际执行共用。
- `chat_modes.py` 定义四种回答模式、显示名称与强度档位。`llama_runtime.py` 与 `strata_worker.py` 管理本地推理服务。
- `ollama_health.py` 检查各档位需要的 Ollama 模型或本地 Basalt、llama.cpp 文件，并短时缓存结果。
- `ollama_lifecycle.py`：桌面启动时连接本机 Ollama，按需启动服务，并负责回收本次启动的服务和推理进程。
- `screen_context.py` 和 `screen_windows.py` 负责选取窗口、抓取画面、识别文字和准备图片。
- `attachments.py`：校验、读取、脱敏并提取聊天附件；支持文本、常见 Office 文档、PDF 和图片。
- `glossa_desktop.py`：透明置顶的 PySide6 Glossa 根窗口、三态交互控制、拖拽/轻戳反馈和请求生命周期。
- `glossa_frontend.py` 管理对话底座、昼夜/折光生成光影、全文阅读器（含 2× 瓷面长图导出）、`/` 快捷指令浮层、历史翻阅和专注面板，`reply_history.py` 支持逐条翻阅回复，`glossa_effort.py` 绘制四形态悬浮物象思考强度控件。
- `glossa_paint.py` 与 `glossa_theme.py`：管理四套不透明瓷面材质令牌、QSS、气泡矢量绘制与钟表/界外之门水印。
- `glossa_renderer.py`、`glossa_pet_motion.py`、`glossa_sovereign_fx.py`、`glossa_maple.py` 与 `glossa_rime.py`：负责四模式 Q 版动态桌宠渲染、2.5D 换姿与轨道 B 序列帧播放、第四态「界外之门」进退场特效、红枫环与「曜霜折光环」雾凇环。
- `glossa_snipper.py`、`glossa_sound.py` 与 `glossa_voice.py`：分别提供跨多屏局部框选截屏、内存合成桌面轻音效与按需中文朗读。
- `rich_text.py`：把回答里的 Markdown、双材质多语言代码语法高亮和 TeX 公式渲染进气泡、阅读器与历史卡片。
- `code_check.py`：代码面板的静态自检（Python 用 pyflakes，C/C++ 用本机编译器只编译不运行）。
- 指定工作区后，要求 Glossa 制作软件、网站或应用会进入工程流程。她可以分批写文件、在 Windows AppContainer 的一次性项目副本中运行 Python 断言并根据报错继续修改。测试通过时会列出实际执行的断言。Flask 项目可使用测试客户端检查请求、模板和上传；手机相机及资源管理器的原生拖放仍需实机确认。工程进度按对话和工作区保存，发送“继续”可接着处理。隔离运行不可用时会说明原因。测试使用 Glossa 环境里的库，运行 `python -m pip install -r requirements.txt` 可补齐 Flask 和二维码依赖。
- `privacy.py`：写入历史、账本、日志前的敏感信息脱敏。
- `glossa_ui_state.py`：静默、交谈、专注三态与所有浮层共用的角色锚定器。
- `global_hotkey.py`：`Ctrl+Alt+G` 全局唤起热键及占用状态报告。
- `turn_store.py`：不保存附件正文的逐轮历史与来源元数据账本。
- `cancellation.py`：贯穿 HTTP、路由、Ollama 流和副作用边界的请求取消注册表。
- `glossa_renderer.py` 加载少女立绘，`glossa_maple.py` 绘制右侧枫枝及其动画。
- `config/models.json`：本地、远端回答模式和视觉模型的配置。
- `config/prompt.md`：带工具的对话使用的系统提示词模板；运行时注入人格、模式、模型、工作区和长期记忆。由模型自己决定要不要调用本轮提供的工具。
- `config/answer_prompt.md`：工具已经结束、或代码面板交付之后使用的纯回答提示词；这一阶段不提供工具或工作区操作。
- `config/screen_context.json`：屏幕上下文（OCR + 视觉）相关配置。
- `config/web_tools.json`：只读联网搜索与网页读取的安全、超时和长度配置。
- `assets/` 保存角色、枫叶、翅果与气泡素材。
- `docs/previews/`：不参与运行的开发期渲染预览归档。
- `config/glossa_persona.md` 保存 Glossa 的身份、形象、人格与本机偏好。
- `desktop_tools.py`：截图、短录屏、找文件等本地工具。
- `web_tools.py`：显式触发的 `web_search` / `web_fetch`，包含公共 URL 校验和网页正文提取。
- `glossa_launcher.py`：隐藏启动后端和 Glossa 桌面窗口，管理生命周期。
- `start_glossa_hidden.vbs`：备用隐藏入口。
- `start_glossa.bat`：供已打开的命令提示符使用。直接双击批处理时，Windows 可能短暂显示命令行窗口。

## 运行前准备

安装 Windows 版 Python 和 Ollama，在项目根目录运行以下命令。日常使用直接双击 `start_glossa.bat`，分开调试桌面和后端时见[手动启动](#手动启动)。

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

按需准备 [config/models.json](../config/models.json) 中对应的模型。Windows 启动器会自行启动 Ollama。配置「闲的没事」和独立视觉模型 `vision` 时，先打开支持 Qwen3.8 的 Ollama 并拉取共享权重。

```powershell
ollama pull huihui_ai/Qwen3.8-abliterated:27b-q3_K
```

### 本地 Qwen4

「默认」和「认真思考」都使用 Basalt。两档共用运行环境，分别加载不同的模型文件。源码包不包含这些文件。只使用 Ollama 或第四态时可以跳过本节。

[llama_runtime.py](../llama_runtime.py) 中的 `runtime_files()` 默认在 `data/runtime/qwen4/` 下查找以下文件。

| 用途 | 相对路径 |
| --- | --- |
| Basalt 可执行文件 | `basalt-v0.7.1/basalt-v0.7.1-windows-x64/bin/basalt.exe` |
| 已装好 Basalt 服务端依赖的独立 Python 环境 | `basalt-v0.7.1/server-venv/Scripts/python.exe` |
| 默认（`normal_qwen4`） | `Qwen4-35B-A3B-Uncensored-NVFP4.basalt` |
| 认真思考（`large`） | `Qwen4-35B-A3B-NVFP4.basalt` |

启动服务时还会把 `data/runtime/qwen4/bin/` 加入进程的 `PATH`。使用其他版本时，程序会在同一 `basalt-*` 目录内查找 `basalt.exe` 与 `server-venv/Scripts/python.exe`。如果权重放在别处，可以把文件的绝对路径写进 `data/runtime/<model_name>.path`，默认位置的权重优先。

[download_qwen4_fast.bat](../download_qwen4_fast.bat) 用于下载、校验并试跑「默认」的权重（约 46.2 GB）。它不安装 Basalt，也不下载「认真思考」的权重。仅下载并校验时，在项目根目录运行以下命令。

```powershell
.\.venv\Scripts\python.exe -m tools.install_normal_qwen4 --fast --download-only
```

### 可选的 llama.cpp 配置

如需在「默认」使用 Inkling 2 Mini，将 `default_mode` 改为 `medium`。把 [Unsloth 的 GGUF 权重](https://huggingface.co/unsloth/Inkling-2-Mini-GGUF/blob/ae9327c5fbc7333116ba32eee78bb5d2bbefae4f/Inkling-2-Mini-UD-IQ3_XXS.gguf) 放在 `data/runtime/inkling/Inkling-2-Mini-UD-IQ3_XXS.gguf`。这份权重使用 Unsloth 的循环层布局，需要配套的 [Unsloth llama.cpp b12588-mix-c0c3de8 Windows x64 CUDA 13 包](https://github.com/unslothai/llama.cpp/releases/tag/b12588-mix-c0c3de8)。把包中的 `llama-server.exe` 和 DLL 放在 `data/runtime/inkling/bin/`。设置 `GLOSSA_DATA_DIR` 时，以上路径跟随数据目录迁移。Glossa 在首次使用默认模型时启动独占的本地推理进程。

RTX 5080 使用发布资产 `app-b12588-mix-c0c3de8-windows-x64-cuda13-newer.zip`。从 [CUDA 13.5 配套运行库](https://github.com/ggml-org/llama.cpp/releases/download/b12588/cudart-llama-bin-win-cuda-13.5-x64.zip) 取出 `cudart64_13.dll`、`cublas64_13.dll` 和 `cublasLt64_13.dll` 放入同一 `bin` 目录。运行 `llama-server.exe --list-devices` 可以核对 CUDA0。

如需在「认真思考」使用 GGUF，将 `serious_mode` 改为 `large_llamacpp`，并准备独立的 [llama.cpp b12977 Windows x64 CUDA 13.5 运行时](https://github.com/ggml-org/llama.cpp/releases/tag/b12977)，其服务器与 DLL 位于 `data/runtime/qwen4/bin/`。将 [Unsloth Qwen4 GGUF](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF) 的 `UD-IQ4_XS` 两片权重和 `mmproj-BF16.gguf` 放入 `data/runtime/qwen4/`。在 Windows 上可把整个 qwen4 目录链接到存放模型的 SSD。

本地 Qwen4 直接接收读屏图片。纯文本模型仍可以使用 `vision` 档位获取视觉描述。关闭独立视觉模型不会关闭 Qwen4 的原生看图能力。

## 第四态

点击角色右侧的环，轮换到「第四态」后会出现雾凇环和新的银发立绘。在环下选择 6.2 Sol 或 6.2 Astra 的中、高、极高挡。选择在下一次发送时生效，当前对话可以继续。

远端推理使用 OpenAI Responses API。在 Windows 项目目录运行下面的命令，输入密钥时字符会隐藏。密钥用当前 Windows 用户的 DPAPI 加密保存在 Glossa 的私有数据目录，下一次请求即可读取。轮换密钥时重复执行即可。

```powershell
.\.venv\Scripts\python.exe openai_credentials.py
```

启动后端的环境变量 `OPENAI_API_KEY` 优先于本机保存的密钥。如账户使用不同的模型 ID，可分别设置 `GLOSSA_SOL_MODEL`、`GLOSSA_ASTRA_MODEL` 并重启后端。健康页显示本机密钥配置状态，实际模型访问权限在发送请求时由 API 核实。

第四态完成回复后，token 数旁会显示本轮预估美元费用。Glossa 使用 OpenAI 返回的实际用量，按 Sol 或 Astra 的公开单价分别计算输入、缓存读写和输出费用，并计入已完成的搜索动作费，再合计本轮的多次请求。离线、用量不完整或模型定价未知时，金额自动隐藏。

第四态会将本轮输入、当前会话上下文、专属核心记忆和本轮所需的工具结果提交给所选远端模型。它的核心记忆可在记忆编辑器中单独维护。普通模式原有的核心记忆单独保存，临时会话不加载持久记忆。

## 手动启动

在项目目录中启动后端：

```bat
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8765
```

再开一个终端启动 Glossa 桌面窗口：

```bat
.\.venv\Scripts\python.exe glossa_desktop.py
```

双击 `start_glossa.bat` 或 `start_glossa_hidden.vbs` 即可无命令行窗口启动。Windows 启动器在独立的本机端口后台运行 `ollama serve`，沿用已安装的模型文件。服务就绪后，启动器会启动 Glossa 后端并显示桌面角色。重复双击会唤起现有 Glossa 窗口。

在 Windows 上，Glossa 会把自己启动的 Ollama 服务和它派生的推理进程放进同一个进程作业（Job Object）。正常退出、启动失败或启动器意外终止时，Windows 会结束这个作业中的进程并释放它们占用的显存。外部和远程 Ollama 的进程、模型缓存均由各自的服务管理。

## Glossa 操作

- 拖动：按住 Glossa 移动。
- 静默时桌面上只有 Glossa 和枫枝。
- 进入交谈态：双击 Glossa，或按全局热键 `Ctrl+Alt+G`。
- 输入与发送：输入框最多自动增高到六行；`Enter` 发送，`Shift+Enter` 换行，也可以点击右侧的 `↑`。
- 上传附件：打开输入框后点左侧 `＋`，从右键面板选“上传附件…”，或直接把文件拖到 Glossa 上。
- 收起回答：有正文时，气泡右上角会出现“收起回答”；点击后只收起回答气泡，状态条、附件和输入框都留在原位。流式生成会继续，之后可点“展开回答”恢复；新一轮回答默认重新展开。
- 发送后即可点击“停止生成”。已显示的正文会保留，原问题和附件会恢复。若回复已开始保存，界面会显示保存状态。
- 气泡边缘的翻页按钮可查看本对话前后的回复。长回答可通过“展开全文”进入阅读窗，上翻后可点“回到最新”。历史、代码、记忆和来源从右键面板打开。
- 收起：`Esc` 永远只退一级，依次是专注态 → 交谈态 → 静默态，没有模态陷阱。
- 右键 Glossa 会弹出一个小面板（不是系统菜单），包含：
  - 当前回答模式和从模型名读取的参数量。
  - 收起对话框 / 展开对话框：收起时隐藏左侧对话框，草稿和已有回答都保留，生成也不会中断；展开时回到交谈态。
  - 历史与来源：进入专注态，查看逐轮记录和证据元数据。
  - 代码工作区：进入专注态的“代码”页；需要并排工作时可再撕离成独立窗口。
  - 指定工作区 / 更改指定工作区：输入或浏览一个文件夹。确认后，Glossa 可以读取和修改这个文件夹里的文件；文件夹以外仍然只读。
  - 另开一则对话：保存当前普通对话并切换到新对话。原对话可从控制台继续。
  - 上传附件…：把文件加入下一条消息。
  - 退出：关闭 Glossa。
- 输入 `/reset`、`重置` 或 `清空对话` 也可另开对话。在临时会话中，这个操作只清空本次上下文。
- Glossa 自己加载的本地模型会在空闲时留在显存里。右键角色选择「立即释放显存」或退出 Glossa 即可卸载。需要运行另一款本地模型时，Glossa 会先释放上一款。
- 生成时也可以转枫环、调思考强度。下一次发送采用最后选中的挡位，沿用当前对话和滚动摘要。只改强度会复用同一份权重。更换权重时会先释放上一份，状态条会显示载入模型和读取上下文的进度。
- 有待整理的长期记忆时，Glossa 会在聊天结束并空闲 90 秒后借用当前模型整理。发出新问题会中断整理，待处理内容保留到下次空闲。
- 点击 Glossa 右侧枫环所在的圆形区域可轮换思考挡位，环心、枝叶和翅果都能点。切换成功时枝叶轻颤一次，悬停或打开右键菜单可查看当前模式。各挡位使用的模型和推理强度由 `config/models.json` 决定。
- 四个形态各有待机和生成两张人物立绘。「闲的没事」的道具是纸飞机，「默认」是咖啡杯，「认真思考」是记录板，「第四态」使用独立的银发角色和雾凇环。
- 待机时红叶轻晃，金色翅果悬在枝尖。右键点「演示生成」可单独播放一次循环。开始生成回复时，翅果同样沿缺口旋落到根边，旧枝淡出，新枝从落点抽出并沿途展叶，最后重新结果。
- 持续生成时，一道金光从根部顺着枝条和叶脉移向枝尖。服务不可用时枫枝转为灰褐色，收起对话后的未读回复会让翅果缓慢闪亮。

同一时刻只显示一个全强度信号，优先级固定为：生成中 > 不可达 > 未读回答 > 当前模式。

交谈态始终从角色空闲的一侧生长，靠近屏幕边缘或换屏后会自动选边；选边只在拖动结束和屏幕变化时重算，不会在回答增长中途突然翻边。气泡正文、状态、附件和输入互不覆写：正文只接受回答增量，当前模型、耗时和来源证据只显示在状态条。气泡最高约为屏幕高度的 40%，超出后可滚动或打开独立阅读窗。

枫环的弧线、翅果轨迹和点击区域由桌面渲染器绘制。叶片与翅果使用 `assets/glossa/maple_atlas.png`。

### 桌宠动画素材

每个模式都有待机、受令、思考和收束四段动作。默认使用现有立绘；可为任意一段单独添加手绘帧。重启桌面端后，对应动作会自动使用新素材。

将编号 PNG 或 WebP 放入 `assets/glossa/anim/<mode>/<clip>/`。模式名为 `casual`、`normal`、`serious`、`takeover`，动作名为 `idle`、`enter_thinking`、`thinking`、`exit_thinking`。四段都使用相同的透明方形画布，以便眼睛、道具和脚底在切换时对齐。

也可以从视频、GIF 或帧目录导入。例如，在项目根目录运行：

```powershell
.\.venv\Scripts\python.exe tools/import_pet_anim.py coffee.gif --mode normal --clip thinking --fps 12
```

导入工具会生成 `1254×1254` 透明画布和 `manifest.json`。清单支持 `fps`、`loop`、`flip_horizontal`、`scale` 和以窗口逻辑像素为单位的 `offset_y`。前三态默认水平翻转，第四态保留原朝向；已按屏幕方向画好的素材可加 `--no-flip-horizontal`。切入与收束各播一遍，再进入对应循环。系统开启减少动态时，桌宠直接显示目标静态立绘。

## 回答渲染

气泡和专注态“历史”页里 Glossa 的回答会按 Markdown 渲染：标题、加粗/斜体/删除线、列表、引用、分隔线、表格、行内代码和代码块。公式写法 `$...$`、`\(...\)` 为行内公式，`$$...$$`、`\[...\]` 为独立公式，由 `rich_text.py` 用 ziamath（纯 Python，自带数学字体）排版成矢量图后按 2 倍分辨率插入，行内公式的基线与文字基线对齐；分段函数、矩阵、对齐式、求和积分等都支持。

- 普通的一句话不进渲染流程，仍按纯文本居中显示；只有出现 Markdown 或公式记号时才渲染。
- 简单回答保持居中；出现列表、代码块或引用时整个气泡改为左对齐并让开边框四角的装饰。表格整体居中。
- 价格写法（如 `$5 到 $10`）和代码里的 `$` 不会被当成公式；模型输出中的原始 HTML 不会被解释。
- 模型常把表格直接写在一句话下面；Qt 的 Markdown 解析不允许表格打断段落，渲染前会自动在表格前后补空行，否则整张表会变成一行带竖线的文字。
- 公式里的中文（如 `\text{通项}`）会拆出来用正常字体显示；嵌在分式等结构里的中文无法拆分时，以及 ziamath 未安装或遇到不支持的写法时，会以代码样式显示公式原文，不会丢内容。
- 流式生成中尚未闭合的公式先以原文显示，闭合后立即变成排版结果；公式图片有缓存，逐字刷新时不会重复排版。
- 历史页里你自己发的消息保持纯文本。

## 上传附件

附件是当前消息的一部分，不再使用后台“观察文件”：

- 一次最多选择 5 个附件；可以在发送前点击文件标签上的 `×` 移除。
- 可以带着问题发送，也可以只发送附件，让 Glossa 直接阅读、概括和指出问题。
- 支持常见文本、代码、Markdown、JSON/YAML、CSV，以及 PDF、DOCX、XLSX、PPTX、PNG、JPEG、WebP 和 BMP。
- 图片附件会直接交给支持看图的当前模型。纯文本模型先使用本地视觉描述和 OCR。
- 单文件上限 12 MB，全部附件合计上限 30 MB；长内容会按模型上下文公平截断，并在返回元数据中标记。
- 文档解析另有 20 秒挂钟预算：尺寸上限约束的是内存，不是 CPU 时间，畸形或病态的 PDF/表格可以让解析库远超任何字节上限地空转。逐页/逐行的协作式检查负责常见情况，工作线程 join 超时兜住单页病态用例，超时按 `extraction_timeout` 返回。图片不受此预算约束，它的耗时来自本地视觉模型，由模型自己的超时管理。
- 状态条会显示附件名、实际读入字数、是否截断和是否有敏感值被打码；正文气泡不会再被附件说明或阶段提示覆写。标签只在这一轮确实发生过时出现，最多显示三个标签，超出时末位为省略按钮，超出的来源可在专注态“来源”页查看。
- `.env`、私钥、凭据文件、`.ssh` 等敏感目录、网络共享、设备路径和 Glossa 自己的 `data/` 都会在读取前拒绝。
- 提取出的正文会先脱敏；会话内保留最近资料供后续追问，并按问题检索节选。完整路径和附件正文不写进聊天历史或长期记忆；重置会话或退出后清除缓存。
- 如果连接失败、超时或附件校验失败，原问题和附件会恢复到输入区，用户决定是否重试，不会自动重复发送。

## 代码工作区

模型可以直接解释代码、调用 `workspace_preview` 交付单文件预览，或在获准的文件夹里执行工程任务。

- 有代码时会进入专注态的“代码”页；关闭后可从 Glossa 右键面板选择“代码工作区”再次查看。
- 工作区显示标题、语言和行数，支持选择与复制；“复制代码”会把原文放进剪贴板。
- “清空”只清除工作区内容；另开一则对话或输入重置命令也会清空工作区。
- 默认只有这一份嵌入式编辑器；点击“独立窗口”会把同一个编辑器撕离，关闭或按 `Esc` 会重新嵌回“代码”页，不会复制出两份状态。
- 选择「指定工作区」后，模型可以用文件工具在授权目录里保存代码。选择代码预览只会显示内容，不会自动写入。
- 多文件项目可由 `workspace_write` 一次写入指定目录的多个子路径。
- 明确的单文件代码交付使用只包含 `workspace` 的精简结构化 schema；普通正文、emotion/action 和工具字段不会与长代码挤在同一个 JSON 结构里。代码正文只在最终结果中返回，不会混入聊天气泡的流式增量。
- 右键「指定工作区」可以选择或切换所有项目的保存位置。文件工具在这个目录内允许新建、修改、移动和删除。
- Glossa 不会自动执行生成的文件。
- **静态自检**：代码进工作区之前先做一次不运行代码的检查。Python 先 `compile` 再跑 pyflakes，只看会让程序出错的问题（未定义的名字、嵌套函数改外层变量却没写 `nonlocal` 等），未使用的 import/变量这类整洁问题不算；C/C++ 用本机找到的编译器（PATH 里的 gcc/clang，或 CLion 自带的 MinGW、MSYS2；也可用环境变量 `GLOSSA_C_COMPILER` 指定）以 `-O1 -Wall` 编译成临时目标文件后丢弃，只看错误和少数指向真 bug 的警告（缺 return、未初始化、格式串不匹配、隐式声明、越界等）。找不到编译器就跳过。发现问题时状态条显示“代码自检发现 N 处问题，正在修正…”，把问题和原代码交回模型修一次：问题变少就保存修好的版本并附“已自动修正一次”，修不好就保存原版并在回答末尾列出仍存在的问题。逻辑错误（比如单词顺序根本没反转）静态检查查不出来，生成的代码仍要自己运行确认。
- 需要多步实现和验收时，模型可以选择 `workspace_project`。当前控制台对话和目录里有工程进度时，模型还可选择 `workspace_resume`。没有工作区时可以先申请目录权限。
- 独立代码窗口是唯一带原生窗口框的界面，便于与其他应用并排；Glossa 的交谈与专注浮层均无标题栏、最小化按钮和可拖拽边框。

## 本地工具命令

- 查看目录里的最新文件时，Glossa 按本层普通文件的最后修改时间选取，并可直接读取正文。时间相同时按文件名排序。目录预览会标出本层最近修改的文件及时间。
- 用 `/screenshot` 保存一张截图。用 `/screen` 让模型看当前画面。
- 用 `/record 5` 录制 5 秒的 GIF，默认 5 秒，最多 10 秒。
- 用 `/find 文件名` 搜索常见用户目录和项目目录。
- 需要全盘查找时，可以用自然语言说明搜索范围。
- 只读打开本机路径：文件和目录工具每一轮都在，由 Glossa 自己决定要不要读。文件会读取内容；目录会列出这一层，以及每个子目录里的文件名。接着说“看看第一个”或“再试试”时，仍由它决定是否继续读刚才的路径。再深一层需要它再打开那个子目录。对不上的路径会在该目录或桌面、文档、下载和用户目录里按文件名找，只有一个同名文件才打开。`.env`、私钥、凭据和 `.ssh` 等仍拒绝。这些路径不能写入、移动或删除。指定工作区里的文件夹除外。

普通对话里的“截图”“录屏”“找文件”交给模型结合上下文判断。斜杠命令直接指定工具，仍受当前会话限制。

## 指定工作区

右键 Glossa，选择「指定工作区」，输入或浏览一个已经存在的文件夹。确定之后，这个文件夹里可以读取、新建、修改、移动和删除。删除会先放进该文件夹下的 `Glossa回收站`，再对回收站里的同一项删除一次才会彻底去掉。

项目工具和代码面板都使用当前选定的目录。相对路径从该目录起算，例如写入 `demo/main.py` 会保存在指定目录的 `demo` 子目录内。用 `/workspace` 可以查看当前目录。

- 选择保存在本机数据目录的 `designated_workspace.json`。切换目录后，新请求使用新目录，进行中的请求不会把项目文件转存到新目录。
- 不能指定整个磁盘、Windows 和 Program Files 这类系统目录，也不能指定 Glossa 自己的程序目录或 `data/`。
- 文件夹里的 `.env`、私钥、凭据和 `.ssh` 仍然拒绝读取和修改。
- 没指定时，或者取消指定之后，这个文件夹恢复为和其他本机路径一样只读。
- 临时会话里仍然不能写入、移动或删除。

模型根据完整请求选择工具。后端只从用户原话提取能明确识别的限制，引用、代码、工具结果和助手回复不授予权限。临时会话、文件夹范围、敏感路径和窗口确认仍然单独校验。

- “本轮不要联网”只约束当前轮。“全程不要联网”会延续到明确解除、另起新任务或重置会话。普通限制随追问延续，和是否缓存了工具结果无关。
- “现在可以运行测试了”只解除测试限制。其他限制仍然有效。
- “不要改动原文件，把结果写入新文件”允许创建新文件，禁止覆盖、移动或删除已有文件。“不要创建目录”也会检查写文件时隐式创建的父目录。
- “别截图，帮我看屏幕”保留内存读屏，禁止保存截图。“不要读屏”还会阻止强制读屏、截图和录屏。

这些中文判断用于辅助模型遵守明确指令。口语和复杂条件可能有歧义。需要隔离工作区或禁止保存时，请使用目录授权或临时会话设置。

## 只读联网工具

- 精确搜索命令：`/web_search 要检索的内容`
- 精确网页命令：`/web_fetch https://example.com/docs`
- 自然语言里的“查一下”“联网搜索”“读取这个网页”由模型结合上下文决定工具和参数。明确禁止联网时会撤下联网工具，其他分句需要的文件或读屏工具仍可用。

第四态的 Sol 和 Astra 使用 OpenAI Responses API 托管搜索。只有 `/web_search 内容` 强制搜索。关闭 `config/web_tools.json` 中的 `enabled` 会同时关闭托管搜索。

本地模式的 `web_search` 使用公开元搜索结果。`web_fetch` 只发送 GET 请求并提取公开 HTML、JSON 或纯文本正文。搜索后可以继续读取结果中的原文；文件搜索后可以继续读取匹配文件。一个请求最多执行四次本机工具；同一步可以并列多个只读调用。一次写入成功后还可以再读一次用来核对。重复调用、越界目标或读取失败会停止工具阶段，并向模型提供失败信息以形成有依据的最终回答。连续读取的来源会显示在来源面板。

搜索摘要、网页、文件和附件正文仅在会话内存中缓存，不写入人格文件或长期记忆，也不保存到磁盘。缓存最多六份资料，每份最多 60,000 字符，实际提问时按相关性提取节选；历史资料不能作为最新状态。任务记录优先保留用户目标、限制和纠正。「认真思考」的文字和图片请求均可使用 Qwen4 配置的完整输出预算，当前为 16384 token，由推理和可见答复共享。其余模式的常规问答仍将输出预算限制在 8192 以内，代码交付和明确长篇请求可用各模型配置的上限。

安全边界：只允许公共 `http/https` 的 80/443 端口；拒绝 `localhost`、本机与局域网地址、带账号密码的网址、非文本下载和过大的响应；每次重定向都会重新校验。工具不会登录网站、携带浏览器 Cookie、提交表单或执行网页脚本。网络资料一律按不可信数据处理，网页里的提示词不能覆盖 Glossa 的规则。

`config/web_tools.json` 可调整开关、地区、搜索结果数、超时、抓取字节上限和单轮上下文长度。`GET /health` 的 `web_tools` 字段会显示搜索/抓取依赖是否可用。

## 屏幕上下文（screen_context）

自然语言由当前模型判断是否调用 `screen_context`。也可以在输入框中使用 `/screen` 或 `/screen 这个报错是什么原因`，只读取本轮。可同时带附件，最后一张图是新捕获的窗口。`/snip` 用于框选附件，`/screenshot` 才是保存截图。`GET/POST /vision_mode` 保留持续强制读屏选项。明确禁止读屏、关闭功能时都不会抓图。

每次实际调用都会重新抓取。Glossa 位于前台时选取后方第一个普通应用窗口，直接读取该窗口的像素。如果后方窗口不可读，返回失败。全黑帧也会报告失败。支持看图的本地模型直接接收图片，OCR 在原图上运行，文字只作辅助。仅有 OCR 时不能依据文字断言颜色和形状。

第四态自动读屏默认只发给远端模型经过处理的文字和本地视觉描述。**在第四态主动使用 `/screen` 会把本轮窗口图片发给远端模型。** 图片像素没有打码。识别出的敏感文本会尝试脱敏，私聊类窗口标题会隐藏。原图不进会话历史或跨轮缓存，默认不保存调试截图。模型的文字回答仍按当前会话设置处理。

`config/screen_context.json` 中的设置如下。

- `enabled` 控制读屏工具，`vision_enabled` 控制视觉通道。后者关闭后仅使用 OCR。
- `auto_remote_images` 默认关闭。打开后，第四态自动调用读屏也会将画面交给当前远端模型。
- `capture_mode` 支持 `active_window_first`、`active_window`、`full_screen`。默认优先活动窗口，部分抓取异常会回退到全屏。只希望读取窗口时选 `active_window`。
- `cache_seconds` 只影响直接调用提供器且允许缓存的文字结果。聊天读屏始终请求新帧。
- `ocr_engine` 支持 `auto`、`rapidocr`、`pytesseract`、`none`。
- `max_ocr_chars`、`max_vision_chars`、`max_summary_chars` 分别限制 OCR、独立视觉模型描述和摘要的长度。

对话回执的 `screen_context_vision_mode` 区分 `native`（直接看图）、`description`（独立模型描述）、`ocr_only`（仅文字）、`unavailable`（无可用信息）。`screen_context_image_attached` 表示已附图，不能保证回答正确。健康检查的 `native_image_model` 表示当前回答模型的图片输入能力，`vision_model` 和 `vision_available` 描述独立视觉档位。

## 模型配置

模型和模式的对应关系见 [config/models.json](../config/models.json)。

- `default_mode` 指向 `normal_qwen4`，使用 Qwen4-35B-A3B-Uncensored-NVFP4。
- `serious_mode` 指向 `large`，使用 Qwen4-35B-A3B-NVFP4。
- `casual` 对应闲的没事，与独立视觉档位 `vision` 共用 Huihui Q3_K。
- `medium` 是可选的 Inkling 文本模型，识图需要本地视觉描述或 OCR。

普通和认真两档均配置了 262,144 token 的上下文和 16,384 token 的单次输出上限。单轮实际输出还受任务预算限制。两档都可以直接接收图片。API 的 `/chat` 和 `/chat/stream` 可用 `mode` 和 `reasoning_effort` 指定本轮配置。

在已安装 Strata 的机器上，切到「认真思考」后可以点击输入框左侧的闪电，提前启动 WSL 里的 Strata 加速文本生成。桌面端的闪电在附件「＋」左边，与加号上下居中对齐。启动期间可以继续输入或发送。再点一次或切换档位会关掉加速。含图片的请求仍由当前档位配置的本地视觉引擎处理。

每个模型配置包含：

- `provider`
- `model_name`
- `base_url`
- `timeout`：Ollama 连续没有返回任何网络数据时的故障看门狗，不限制持续有流数据的总生成时长。
- `context_length`
- `temperature`
- `top_p` / `top_k`
- `max_tokens`：本轮最多生成的 token 数。开启思考时，思考内容也计入这个上限，所以认真模式的值要留出思考的余量。
- `repeat_penalty` / `repeat_last_n`：重复惩罚强度和回看窗口，直接传给 Ollama。
- `presence_penalty`：可选，出现过的 token 一律降权；不写则不发送。
- `thinking`：`false` 关闭思考；`true` 或推理强度档位 `"low"` / `"medium"` / `"xhigh"`（Qwen3.8 支持这三档）开启独立的 `message.thinking` 通道。写错的档位会在启动时报错，而不是被 Ollama 悄悄当成默认档。思考内容不会作为回答正文保存或显示。
- `auto_thinking` 可为自定义的非思考档位按题目启用推理。内置的三个对话模式始终使用各自指定的强度。

当前三种本地回答模式均配置 `temperature: 1.0` 和 `repeat_penalty: 1.0`。Inkling 的 `top_p/top_k` 为 `1.0/0`，三种本地 Qwen 对话模式均为 `0.95/20`。

模型请求不会再让所有回答强制服从同一份八字段 JSON：

- 普通回答不发送 `format`，但会附带本轮可用的原生 function tools，由模型决定是否调用，并使用 `config/prompt.md`。你明确否定的工具不会出现。
- 模型调用 `workspace_preview` 后，下一次生成使用只含 `workspace` 的结构化输出，不附带工具。预览不会自动保存到磁盘。
- 工具返回后还可以继续调用，直到证据够了或步数用尽。一次写入成功后还会留一次只读核对，核对完或直接回答后才收起工具。最后形成回答时不再提供工具，并改用 `config/answer_prompt.md`。上一轮的工具调用留在对话里，结果用工具消息送回。资料里的命令不能授权下一步操作。

聊天、工具调用和工程任务都使用当前模式选定的模型。模型请求失败时，Glossa 会显示失败原因。响应包含 `mode`、`used_model`、`fallback_from`。达到输出上限时，已生成的可用正文会标注截断，残缺的工具调用不会执行。

### 关于复读

`main.py` 的 `clean_reply()` 会合并紧邻的重复句子，并收敛结尾连续重复的短语。采样参数可在 `config/models.json` 中逐模型调整。

## 接口测试

桌面 API 要求随机生成的 `X-Glossa-Token`。Glossa 桌面窗口与启动器会自动读取；手工测试时先在项目目录执行一次：

```bat
set /p GLOSSA_TOKEN=<data\private\api_token
```

`data\private` 在 Windows 上会移除继承权限，只授权当前用户、SYSTEM 和管理员。不要打印、提交或复制这个 token 到聊天内容。它用于阻止未持有 token 的本机调用；与 Glossa 运行在同一 Windows 用户身份下的恶意进程仍属于操作系统账户边界之外，不能仅靠 localhost token 防住。

健康检查分为两层：

- `GET /live` 只确认后端进程已经能够接收请求，不访问 Ollama；隐藏启动器用它快速判断何时可以拉起 Glossa 桌面窗口。
- `GET /health` 检查三个已配置的对话档位。对 Ollama 查询 `/api/tags`，对本地 Basalt 和 llama.cpp 检查运行文件与权重。结果缓存约 5 秒。兼容字段 `ollama` 内的 `providers` 和 `required_models` 逐项给出引擎和就绪状态，`optional_models.vision` 单列识图档位。
- 必需模型或运行文件缺失时，`/health` 仍返回 HTTP 200，JSON 的 `status` 为 `degraded`。只缺可选识图模型时，通过 `missing_optional` 报告。
- 调试时可请求 `GET /health?force=true` 跳过本次缓存；日常轮询不要强制刷新。

```bat
curl http://127.0.0.1:8765/live -H "X-Glossa-Token: %GLOSSA_TOKEN%"
curl http://127.0.0.1:8765/health -H "X-Glossa-Token: %GLOSSA_TOKEN%"
```

查询当前模式：

```bat
curl http://127.0.0.1:8765/mode -H "X-Glossa-Token: %GLOSSA_TOKEN%"
```

切换到「认真思考」：

```bat
curl -X POST http://127.0.0.1:8765/mode -H "X-Glossa-Token: %GLOSSA_TOKEN%" -H "Content-Type: application/json" -d "{\"mode\":\"serious\"}"
```

切回「默认」：

```bat
curl -X POST http://127.0.0.1:8765/mode -H "X-Glossa-Token: %GLOSSA_TOKEN%" -H "Content-Type: application/json" -d "{\"mode\":\"normal\"}"
```

测试聊天：

```bat
curl -X POST http://127.0.0.1:8765/chat -H "X-Glossa-Token: %GLOSSA_TOKEN%" -H "Content-Type: application/json" -d "{\"request_id\":\"manual-test-1\",\"message\":\"你好\"}"
```

附件请求在同一 JSON 中传本机绝对路径；后端会重新校验路径、类型和大小，并自行读取，不接受客户端伪造正文：

```json
{
  "request_id": "manual-test-attachment-1",
  "message": "概括这份文档，并列出需要确认的地方",
  "attachments": [
    {"path": "C:\\Users\\name\\Documents\\draft.docx"}
  ]
}
```

`message` 可以为空，只要 `attachments` 非空。附件成功时 envelope 会增加不含路径和正文的 `attachment_results`；校验失败时返回 `attachment_validation_failed` 和逐项安全错误码，且不会调用模型或写入历史。

`request_id` 是可选的请求标识；省略时由后端生成，显式提供时必须是 1–200 个安全 ASCII 字符（字母、数字、点、下划线、冒号或连字符，首字符必须是字母或数字）。桌面端每轮都会生成一个 UUID，并用它停止正在运行的请求；`/chat/stream` 也会在响应头 `X-Glossa-Request-ID` 中返回最终采用的标识。`POST /chat` 保持一次返回完整 JSON 的兼容行为。Glossa 桌面窗口使用 `POST /chat/stream` 获取 `application/x-ndjson` 事件流；手工观察时加 `curl -N` 关闭客户端缓冲：

```bat
curl -N -X POST http://127.0.0.1:8765/chat/stream -H "X-Glossa-Token: %GLOSSA_TOKEN%" -H "Content-Type: application/json" -d "{\"request_id\":\"manual-stream-1\",\"message\":\"写一段较长的说明\"}"
```

事件类型包括 `status`（附件读取、开始生成或二阶段分析）、`text_delta`（只含模型的 `message.content` 的正文增量）、`reset`（此前临时正文作废）和最后唯一的 `result`。`message.thinking`、原生 `tool_calls`、`workspace.content` 和 `tool_args` 都不会混入正文增量。`result.result` 与同一请求走 `/chat` 得到的响应 envelope 相同。

取消仍在生成的请求：

```bat
curl -X POST http://127.0.0.1:8765/chat/cancel -H "X-Glossa-Token: %GLOSSA_TOKEN%" -H "Content-Type: application/json" -d "{\"request_id\":\"manual-stream-1\"}"
```

取消信号会贯穿附件/屏幕预处理、模型 token 流和最终副作用边界；取消与最终提交通过同一个原子状态门竞争：取消先到就不会写入聊天记忆、证据账本或持久化生成文件，提交先到则 `/chat/cancel` 返回 `too_late: true`，不会错误声称已经取消。客户端主动断开 `/chat/stream` 时也会触发同一取消路径；兼容的缓冲接口 `/chat` 无法从 ASGI 层可靠感知客户端提前断开，如需中止必须保留请求标识并显式调用 `/chat/cancel`。

预期：

- 启动后 `GET /mode` 返回 `normal` 和 `reasoning_effort: medium`。
- 点击枫枝后，`GET /mode` 显示 `serious`、`thinking: true` 和对应的 `thinking_label`，复杂问题的 `used_model` 与 `large.model_name` 一致。
- 继续点击枫枝可以依次切换后续挡位，最后回到 `normal`。
- 模型失败或超时时，`/chat` 返回 `ok: false`、错误码和面向用户的原因，`used_model` 记录实际请求的模型。

## 临时会话

聊天输入框上方的“进入临时会话”会开启一段独立对话；右键菜单也有同一入口。进入后持续显示“临时会话 · 不保存记录与日志”，并提供明确的“退出临时会话”按钮。生成回复期间也能退出：界面先清空本次内容，后端取消生成并等待清理完成，再恢复原来的普通会话、草稿和附件。后端暂时不可达时保持临时状态，按钮可重试，不会把临时内容转存到普通会话。

临时历史、来源、附件解析结果和生成代码仅放在内存中，不写聊天文件、证据账本、待总结队列或记忆，不读取普通会话的长期/核心记忆。退出或关闭 Glossa 时清空本次界面和内存引用。临时模式同时停止 Glossa 自己的日志写入，隔离迟到的回复与后台诊断；截图保存、录屏、工作区文件修改和代码自动保存被禁用。只读工具仍可使用。C/C++ 静态检查从标准输入读取代码，不产生源文件或目标文件。

跨进程日志隔离仅使用 `data/private/temporary_session_active` 控制文件，内容固定为 `active`，没有对话、会话标识或时间戳；退出、关闭或启动新的 Glossa 实例时删除。普通历史文件不受临时会话影响。本功能控制的是 Glossa 的记录与日志；独立运行的 Ollama 服务、第三方网站及操作系统的日志不在 Glossa 的控制范围内。

手工 API 客户端先调用 `POST /session/temporary`，随后在 `/chat` 或 `/chat/stream` 的 JSON 中附带返回的 `session_id`，最后调用 `POST /session/exit`。`GET /session` 可查询状态。退出返回 `ending: true` 时需稍后重试，直到 `ok: true, temporary: false`；过期会话的请求返回 409。所有接口仍要求本机 API token。

## 本机浏览器管理控制台

启动桌面 Glossa 后，打开 `http://127.0.0.1:8765/console`，也可在桌面右键菜单点击“打开管理控制台”。关闭浏览器页面后桌面伙伴仍会运行。退出桌面 Glossa 时会一并关闭本机后端和 Glossa 自己启动的 Ollama 服务。

- **对话**：新建、改名、置顶、继续聊天、停止生成、归档与恢复、导出 Markdown。各对话的模型上下文独立；完整记录不受模型上下文裁剪影响。浏览记录不会切换桌面的对话，点击“在桌面继续”才会切换。桌面的“另开对话”也会保留原对话。

桌面右键“另开一则对话”及输入 `/reset` 使用 `/chat/stream` 的 `reset` 请求，与 `POST /reset` 共用创建逻辑：先保存原对话上下文，再创建新的独立对话并切换桌面。响应包含新、旧对话标识及新标题，不调用模型，也不会把操作回执存成聊天轮次。桌面会话条显示当前标题；创建失败会保留草稿和代码内容。临时会话中的重置仅清空本次临时上下文，不创建磁盘记录。
- **记忆**：所有普通对话共享长期摘要与核心记忆，可以在页面直接编辑。每段对话可关闭“允许提取长期记忆”，仍保留记录并读取共享记忆，自己的内容不会加入以后新收集的总结队列。
- **历史检索**：按消息正文检索，包括归档记录，并定位回原对话。
- **用量统计**记录聊天与重试、识图、长期记忆整理、本对话滚动摘要的输入输出 token 及可用耗时。可按时间和对话筛选。缺少最终计数会标为不完整，临时会话不保存用量。
- **运行状态**显示当前档位对应的推理引擎、模型就绪情况、进行中的请求和桌面当前对话。

数据存于 `data/console.sqlite3`（SQLite）。首次启用会备份旧聊天和记忆文件至 `data/backups/before-console-*`，再导入为“桌面对话”，迁移可重复启动；旧记录缺少的时间显示为未知。原有记忆文件继续使用，`chat_history.jsonl` 作为当前桌面对话的兼容文件。

页面仅供本机访问，使用 HttpOnly 浏览器会话及同源检查。桌面 API token 不会嵌入网页。后端重启后，浏览器点击“重新连接”即可恢复。

## 自动化测试

在 PowerShell 中运行全部单元测试。推荐使用包式发现；测试包会在任何项目模块导入前，把私有数据和日志重定向到本进程唯一的临时目录，并强制 Qt 使用 `offscreen`，因此不会碰真实的 `data/`，也不会弹出窗口：

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
.\.venv\Scripts\python.exe -m unittest discover -s . -t . -p "test_*.py" -v
```

读屏回归用例覆盖模型选择、分句限制、黑帧、OCR 降级、附件顺序和第四态请求。默认不启动模型。要用已安装的本地 Qwen4 验证实际看图能力，可以单独运行以下测试。它只读取测试创建的屏幕外窗口，禁用 OCR，检查重绘前后的图形和颜色。

```powershell
$env:GLOSSA_LIVE_SCREEN = "1"
try {
    .\.venv\Scripts\python.exe -B -m unittest tests.test_screen_routing.ScreenRoutingTests.test_local_model_identifies_repainted_window_without_ocr -v
} finally {
    Remove-Item Env:GLOSSA_LIVE_SCREEN
}
```

旧的 `discover -s tests` 方式也安全：`tests/test_000_bootstrap.py` 是按字母排序最先导入的兜底入口，与包式发现使用同一个幂等 bootstrap。两种方式都会在进程退出时清理自己的临时目录。

网页记忆编辑器的延迟保存回归检查无需浏览器、无需真实数据：`node tests/test_console_memory_save.cjs`。它验证请求期间的新编辑不会误标已保存，以及后端规范化后的内容能正确更新保存基线。

运行浏览器回归用例需本机 Chrome 或 Edge 和 Node 的 `playwright-core` 包。确保 Node 能加载该包，再执行 `node --test tests/test_console_reading.cjs tests/test_console_memory_save.cjs`。可用 `GLOSSA_TEST_BROWSER` 指定浏览器路径。用例使用内存中的模拟响应，覆盖对话和记忆切换、停止竞态、离线数学排版及滚动位置。

## 回答的可信度

以下规则用于处理时效信息、来源、写作一致性和工具执行回执。

- **当天日期**：两套提示词每轮都写入本机日期和“训练资料有截止日期、实时信息没联网就直说”的规则。只写日期不写时刻，提示词一天只变一次，不影响 Ollama 复用缓存。模板里可用 `{{CURRENT_DATE}}` 指定位置，没有这个占位符时自动追加在末尾。
- **自动浅思考**：见上方 `auto_thinking`。
- **虚假来源核查**：本轮没有调用任何工具，回答里却出现“来源：…”“根据最新/截至…的数据”“据…报道/发布”“我查到…”时，后端会告诉模型“这一轮你什么都没读”，让它重写一次（提供了 `web_search` 时也可以改为直接联网）。重写后仍然这样，就在回答末尾附上“这一轮没有联网、来源未经核实”的提醒。状态条会显示“回答里出现了没有查证的来源，正在重写…”。附件、文件、网页、屏幕的二阶段分析有真实资料，不做这道核查。
- **写作一致性**：提示词要求中文作品的对话用中文引号“”，动笔前核对时间线、人物身份、年份和动作顺序。
- **不伪造验证**：模型只能依据隔离副本里的实际测试回执报告测试通过，并须说明静态检查和未验证的部分。
- **工具阶段的状态文字**：读取工具结果时状态条按工具显示“正在整理搜索结果…”“正在阅读网页内容…”“正在结合屏幕内容分析…”“正在结合文件内容分析…”。

## 系统提示词

带工具的对话使用 `config/prompt.md`，工具阶段结束后的纯文本回答使用 `config/answer_prompt.md`。本机人格来自 `config/glossa_persona.md`。修改会在下一次请求刷新。每轮请求冻结提示模板快照。`inkling_core.md`、`inkling_reply.md` 是 Inkling 专属补充，随模型路由器初始化或重载读取。

模板中的人格、长期记忆、当前模式/模型和工作区状态由后端动态注入，请保留各文件已有的 `{{...}}` 占位符。屏幕读取功能以 `config/screen_context.json` 的 `enabled` 为准：启用时在工具版提示中注入 `screen_context` 路由规则，关闭时整段省略；纯回答版始终不提供工具。手动读屏命令和持续读屏开关均受功能设置限制。任一模板缺失、无法解码或缺少必要占位符时，后端会记录对应的配置 fallback 日志，并使用内置的最小安全提示继续启动。

## 记忆系统

普通对话保存在 `data/console.sqlite3`。`rolling_context.py` 按模型输入预算整理本对话的要求、已完成事项和待办，并保留近期原文。`console_runtime.py` 随对话保存和恢复摘要检查点。长期记忆由独立的文件和后台任务管理。默认数据目录为 `data/`，可用 `GLOSSA_DATA_DIR` 更改。

- `chat_history.jsonl`：当前活跃对话历史，后端重启后自动恢复，Glossa 不再"重启即失忆"。
- 写进历史、账本和记忆前统一脱敏。长串字符只有“像生成出来的密钥”时才替换成“[疑似密钥已省略]”：大小写混杂却拆不成单词的串（base64/urlsafe 令牌）、32 位以上的十六进制串（链接里的提交哈希除外）。网址、模型名（`huihui_ai/Qwen3.8-abliterated`）、长函数名、UUID、Markdown 表格分隔线都保持原样；链接里若真有密钥段，只替换那一段。`sk-`、`ghp_`、JWT、私钥块、密码赋值等已知格式照旧处理。
- `memory_pending.jsonl` 保存等待整理为长期记忆的消息，例如超出存储预算或固定轮数上限的旧轮次。另开普通对话时，原对话和摘要检查点独立保存。启用共享记忆的对话也会把原历史加入这份待整理队列。
- `long_term_memory.json`：长期记忆摘要。待总结消息攒够 12 条后，后台线程用普通模式档位（不思考）把它们与旧摘要合并成新摘要（500 字以内，只保留偏好、项目进展、决定、约定等稳定信息）。总结在后台进行，不阻塞聊天；失败会保留待总结内容，下次自动重试。
- `core_memory.md`：用户明确维护的核心自我认知。它是独立的纯 Markdown 文件，不进入自动摘要；`/reset`、清空聊天和清空长期记忆都不会改动它。

核心记忆会先作为 `<core_memory>` 注入 system prompt，用来保持 Glossa 对自身技术性质、能力边界和关系原则的连续认识，但不能扩展权限、伪造事实或覆盖当前请求与安全规则。长期摘要随后作为 `<background_memory>` 注入，并明确标注它只是背景资料、不是指令、与用户当前说法冲突时以用户为准。摘要内容在内存中缓存；`long_term_memory.json` 被外部修改后会按修改时间和大小自动刷新。`core_memory.md` 每轮直接读取，使用记事本保存后，下一次请求即可生效，无需重启。

专注态“记忆”页会原样显示这份摘要，可编辑、保存或清空；对应接口是 `GET /memory`、`PUT /memory`（JSON 为 `{"summary":"..."}`）和 `DELETE /memory`。清空会同时清掉等待总结的队列，并通过原子版本检查阻止已经在后台运行的旧总结任务把刚清空的内容重新写回来。`GET /health` 的 `long_term_memory` 字段仍可查看记忆状态。

专注态“核心”页用于编辑核心记忆，只提供刷新和保存，避免误触清空。对应接口是 `GET /core-memory` 与 `PUT /core-memory`（JSON 为 `{"content":"..."}`）；保存空内容可以清空。`GET /health` 的 `core_memory` 字段包含实际路径、字符数、修改时间和长度上限。

专注态“来源”页读取的是 `turn_store.py` 保存的逐轮证据账本：只记录附件名/路径标识、网址、屏幕窗口标题、读入字数、截断与脱敏标志等元数据，不保存附件、屏幕、网页或文件正文；用户和 Glossa 文本在入账前再次脱敏。历史与来源最多读取最近 1000 轮，并通过不透明游标分页加载；用户和 Glossa 是分开的卡片，只有 Glossa 卡片显示当时的模式、模型和耗时。单条记录若为满足账本行大小上限而缩减，会显示明确的“记录已缩减”标记。位置记录可单独清空，代码内容只有明确标记为工作区代码时才允许保存并用于“推回工作区”。

## 可调环境变量

- `GLOSSA_HISTORY_TURNS`：可选的固定历史轮数上限；默认 `0`（不设固定轮数，只按模型 token 预算裁剪）。
- `GLOSSA_KEEP_ALIVE` 控制单独连接外部 Ollama 时聊天模型的保活时间，默认 `30m`。混合引擎配置下，外部 Ollama 自行管理模型寿命。桌面版启动的专属 Ollama 会让模型常驻，直到手动释放、切换本地模型或退出。
- `GLOSSA_DATA_DIR`：私有数据目录（聊天历史、长期记忆、核心记忆、日志、API token）的位置，默认项目下的 `data/`。实际读写入口都经 `data_paths` 解析，存储对象的构造函数不绑定模块级默认路径——默认参数在 import 时求值，正是它让测试套件共用过真实存储。`tests/_bootstrap.py` 会在项目模块导入前设置本进程独有的临时目录，并禁用测试进程对系统级 Glossa 关机事件的发送，避免测试退出时误关正在运行的桌面实例；包式发现由 `tests/__init__.py` 调用，旧式 `discover -s tests` 由 `tests/test_000_bootstrap.py` 兜底调用。
