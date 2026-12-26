# 极域教师端模拟器 · 图形界面版

根据两个参考视频（极域课堂管理系统软件 V6.0 2016 豪华版）的界面样式，为
`teacher_sim .py` 编写的图形化界面。协议引擎仍来自原脚本，命令行交互被替换为
原版风格的窗口界面。

> 原文件 `teacher_sim .py` 未被修改；本目录中的 `teacher_gui.py` 是可独立运行的单文件版本。

## 文件说明

| 文件 | 说明 |
|---|---|
| `teacher_gui.py` | 单文件主程序：原协议引擎 + 图形界面 |
| `启动图形界面.bat` | Windows 下双击启动 |
| `安装依赖.bat` | Windows 下双击安装依赖（首次使用） |
| `requirements.txt` | Python 依赖列表 |
| `preview/` | 界面预览图（主界面、列表视图、白板、无学生提示、考试下拉菜单等） |
| `index.html` | 项目介绍 / 下载网页（含 Python 安装包直链、更新记录与完整包下载），双击即可在浏览器中打开 |
| `downloads/python-3.9.11.exe` | Python 3.9.11 Windows 安装包（约 26.7 MB；SHA-256 `28c7a2b0d8c0634ce2c00ea76471873a85a1ebaf08cae1b4a431abbbbe94ca9e`）。**不要提交到 GitHub 仓库**，请上传到 Releases（见下方部署说明） |
| `JiYuTeacherGUI.zip` | 轻量完整包（主程序、批处理、依赖列表、说明文档、预览图与项目网页；不含 Python 安装包） |
| `GITHUB_DEPLOY.md` | GitHub Pages 部署与 Releases 上传步骤 |
| `DISCLAIMER.md` | 软件免责声明、合法授权使用范围、责任限制与第三方组件说明 |
| `DISCLAIMER.docx` | 一页版 Word 免责声明 |
| `README.md` | GitHub 开源项目首页说明 |
| `LICENSE` | MIT 开源许可证 |

## GitHub Pages 部署

GitHub 网页上传限制单文件不超过 25 MB，而 `python-3.9.11.exe` 约 26.7 MB，不能放进仓库代码区。
正确做法是把安装包上传到 **GitHub Releases**，网页按钮通过 Releases 直链下载，仍然不会跳转官网页面。

完整步骤见 [GITHUB_DEPLOY.md](GITHUB_DEPLOY.md)。简单来说：

1. 当前部署仓库：<https://github.com/win363639-ui/jiyuteachergui>；把 `JiYuTeacherGUI/` 中的仓库文件上传到仓库根目录（不要上传 `downloads/python-3.9.11.exe`）。
2. 在新仓库的 Releases 中把 `python-3.9.11.exe` 作为附件上传（文件名保持不变）。
3. 在仓库 Settings → Pages 中把发布分支设为 `main` / 根目录。
4. 打开 `https://win363639-ui.github.io/jiyuteachergui/`；网页中的 Python 下载按钮指向
   `https://github.com/win363639-ui/jiyuteachergui/releases/latest/download/python-3.9.11.exe`。

## 运行

### Windows

1. 首次使用先双击 **`安装依赖.bat`**。脚本会先把 pip 全局源设置为清华镜像
   `https://pypi.tuna.tsinghua.edu.cn/simple`，再用清华源安装依赖。
2. 双击 **`启动图形界面.bat`**，或在该目录执行：

```bat
python teacher_gui.py
```

如果只想预览界面（注入 4 个示例学生，不参与真实网络交互），可执行：

```bat
python teacher_gui.py --demo
```

> 需要带 Tkinter 的 Python。项目已随包提供 `downloads/python-3.9.11.exe`（Windows 安装包，自带 Tkinter），可直接从网页下载。

### macOS / Linux

```bash
python3 -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
python3 teacher_gui.py          # 或加 --demo 预览界面
```

## 界面还原说明

| 视频中的界面元素 | 本程序 |
|---|---|
| 标题栏 `极域课堂管理系统软件V6.0 2016 豪华版` | 自绘标题栏，右侧含折叠/设置/帮助/最小化/最大化/关闭 |
| 顶部工具栏：学生演示、网络影院、视频直播、共享白板、监控、远程命令、讨论、分组教学、考试、调查、抢答竞赛、文件分发、文件收集 | 全部保留，并按原版图标风格自绘；因视频左侧被裁切，补上了“屏幕广播 / 语音广播”两个按钮 |
| 左侧“所有成员”页签、`+` 按钮、学生头像卡片（头像 + 五星 + 名称） | 已实现；图标卡片视图与视频一致 |
| 左侧详细信息列表：`名称 / IP 地址 / 系统类型 / 网络利用率 / 电池电量`，以及“正在使用的策略 / 全部开放”分组 | 通过左上角“图标 / 列表”切换 |
| 左下列表底部“创建分组 / 配置” | 已实现 |
| 右侧快捷区：黑屏安静、取消黑屏安静、自动连接、管理班级 | 已实现，且接入协议或菜单 |
| 右侧“事件 / 消息”页签、日志区域、“阻止”按钮 | 已实现；“事件”实时显示原引擎日志与命令输出，“消息”显示聊天记录 |
| 右侧麦克风/音量滑块、时钟、学生计数 `00/00` | 已实现（滑块为界面装饰；计数为选中/在线） |
| 共享白板：白色画布、提示文字“请单击“共享”按钮将展示给学生”、底部工具栏、右侧“学生 / 历史记录”与“协作 / 个人绘制” | 已实现，可实际书写；点击顶部“共享白板”或右上角“返回主界面”切回主界面 |
| 无学生时点击“屏幕广播”的提示框 | 完整复刻原版提示框样式与文字：`在开始 屏幕广播 之前，必须先至少连接一个学生` |
| “考试”下拉菜单（创建试卷、开始考试、评分、创建答题卡等） | 按视频复刻下拉菜单样式与条目 |

界面预览（由控件状态生成的示意图，实际显示会因系统字体与 DPI 略有差异）：

- 主界面：`preview/main.png`
- 详细信息列表：`preview/main_list.png`
- 共享白板：`preview/whiteboard.png`
- 无学生状态：`preview/main_empty.png`
- 无学生提示框：`preview/dialog_error.png`
- 考试下拉菜单：`preview/exam_menu.png`

## 功能对照（哪些是真实协议功能）

| 界面入口 | 实际行为 | 协议/实现 |
|---|---|---|
| 监控 / 双击学生卡片 | 打开多画面屏幕监视窗口，显示学生端上报的预览缩略图 | LANT/TNAL 预览重组 |
| 学生演示（或右键“连续观看屏幕”） | 启动连续屏幕观看窗口 | TCP/UMSP channel 10，H.264/JPEG |
| 监控窗口“连续观看 / 远程控制” | 观看学生屏幕 / 建立交互式远程控制 | `view`、`control`（`start_remote_view`、`start_remote_control`） |
| 远程命令 | 远程运行程序、打开网页/文件、查看学生信息、获取进程/窗口列表、结束进程/应用、关机/重启 | 原脚本的 `send_run_program`、`send_open_url`、`request_info`、`send_kill`、`send_shutdown` |
| 讨论 | 发送聊天消息，查看收到的学生消息 | MESS type 0x800 |
| 黑屏安静 / 取消黑屏安静 | 对选中学生（未选中则全部）发送黑屏/解锁；可在“设置”里调整锁键鼠、自动解锁秒数、提示文字 | MESS + COMD 双路径 |
| 抢答竞赛 | 发起抢答（先抢先得，学生按抢答键）或问答（学生提交答案，按参考答案自动判分）；支持公布正确/错误、下一题、结束本轮 | `CResponseTransaction` 协议：RPAN/RPAA/RPAR 数据包，固定事务 GUID |
| 分组教学 | 本地把选中学生分组，可整组群发消息或监视 | 本地分组 + 现有聊天/监视能力 |
| 共享白板 | 本地电子白板：笔、橡皮、直线、矩形、椭圆、颜色、清空、保存 PostScript | 本地绘制 |
| 自动连接 | 界面开关并记录日志 | 仅切换界面状态；引擎仍持续发送 NANC/CANC 宣告以保证发现 |
| 管理班级 | 全选/取消、刷新、自动连接、设置、帮助 | 本地界面管理 |
| 阻止 | 停止全部连续观看与远程控制会话 | 调用 `stop_remote_view`、`stop_remote_control` |
| 共享白板“共享” | 本地演示状态，记录日志 | 未实现向学生端的网络共享协议 |

**仅为界面演示、未实现网络协议的功能**：屏幕广播、语音广播、网络影院、视频直播、
考试、调查、文件分发、文件收集，以及共享白板的网络广播。点击后会弹出与原版风格
一致的友好提示，不会发送任何指令。

## 抢答竞赛（本轮新增，协议实现）

依据 `ju.zip` 中官方 `LibBaseTrans.dll` 的 `CResponseTransaction` / `CResponseClientTransaction`
和 `LibResponse.dll` 的固定事务 GUID 实现：

- 事务头：`magic(u32) + version(0x10000) + body_len(u32) + GUID(16 字节)`。
- 教师 → 学生公告 `RPAN`（104 字节 body）：状态（0 空闲、1 准备、2 思考、3 可作答/抢答、
  4 有人抢答成功、5 本轮结束）、轮次、模式（0 抢答 / 1 问答）、思考/答题总时长与已用毫秒、
  奖励标志、抢答者 IP 与姓名、教师 IP。
- 学生 → 教师 `RPAA`：成员 IP、答题标志、答案长度、UTF-16LE 答案。
- 教师 → 学生 `RPAR`：轮次、模式、正确性标志，用于向学生反馈判定结果。
- 抢答模式下首个有效 `RPAA` 成为抢答者，随后可“判定正确/错误”；问答模式下按参考答案
  （可区分大小写）自动判分，全部学生提交或超时后本轮结束。
- 公告同时通过主/会话两个通信层地址发送，并单播给参与学生；接收端两个现有 UDP 套接字
  都会把 RPAA 交给该模块处理。

界面入口：顶部“抢答竞赛”下拉菜单 →“发起抢答 / 开始问答 / 抢答或问答控制面板”。
真实学生端是否能按预期显示抢答界面，仍需要在有学生端的环境中联调确认。

## 操作提示

- 单击学生卡片选择；`Ctrl`/`Command` 多选，`Shift` 连选；右键卡片有快捷菜单。
- 未选择学生时，快捷动作默认作用于所有已登录学生。
- 下拉按钮（带小三角）点击箭头展开菜单；例如“监控”“远程命令”“考试”。
- 标题栏右侧：︾ 折叠/展开右侧面板，⚙ 打开设置，？ 打开帮助。
- `F11` 最大化/还原，`Ctrl+Q` 退出，`Esc` 关闭下拉菜单/子弹窗。
- 设置中可调整黑屏参数、打开日志文件 DEBUG 级别、打开日志目录。
- 原脚本使用的环境变量全部保留并继续生效（`TEACHER_IP`、`TEACHER_CHANNEL`、
  `TEACHER_PEER_IP`、`TEACHER_NETWORK`、`TEACHER_NAME`、`TEACHER_TCP_PORT`、
  `TEACHER_CONTROL_PORT`、`TEACHER_CONTROL_MODE`、`TEACHER_VIEW_DUMP` 等）。

## 与原脚本的差异

1. **不再弹出 PowerShell 日志窗口**，日志改为显示在界面右侧“事件”页签，同时写入文件日志。
2. **日志和预览图位置**：从桌面改为程序目录下的 `logs/`；如果程序所在目录不可写，则回退到
   `~/teacher_gui_logs`。学生屏幕预览图保存在 `logs/preview_<IP>_*.jpg`，连续观看画面在
   `logs/teacher_remote_view/`。
3. **不再使用命令行提示符 `teacher>`**；原命令行能力改为按钮、菜单和子窗口。
4. 协议引擎、线程、定时器与原脚本保持一致；GUI 中仅替换了 `LOG_DIR` 并移除了
   `spawn_log_window()` / `command_loop()` 的启动，改为图形主循环。

## 已验证内容与限制

- 已在 macOS + Python 3.12 + Tk 8.6 + Pillow 上运行界面冒烟测试：
  主窗口布局、学生卡片选择/多选、列表视图、下拉菜单点击与外部关闭、各子窗口开关、
  设置保存、白板绘制与清空、窗口最小化/最大化、无学生提示等均通过。
- 使用 `--demo` 注入的示例学生（`192.0.2.x`）测试了黑屏、解锁、聊天、远程运行等调用链路，
  没有出现界面异常。
- **本环境没有 Windows 与极域学生端，未进行真实学生端的联调测试**；连续观看、远程控制
  以及本轮新增抢答/问答的实际效果取决于原脚本的连接逻辑、学生端状态、防火墙与网络环境，
  请先在隔离的授权测试环境中验证。
- 其余原版界面功能（屏幕广播、语音广播、网络影院、视频直播、考试、调查、文件分发、文件
  收集、共享白板网络广播）本轮尚未接入协议，原因见后文“仍需完成的部分”。
- 黑屏“永久”模式（自动解锁时间设为 0）需要手动点“取消黑屏安静”解锁，请谨慎使用。
- 预览图是界面控件状态的程序化渲染结果，用于展示布局；真实窗口由 Tk 渲染。

## 仍需完成的部分

本轮使用 `ju.zip` 中安装的教师端二进制（TeacherMain.exe、LibBaseTrans.dll、LibResponse.dll、
LibShareBoard.dll、LibFileCast.dll、LibFileRecv.dll、LibProjector.dll、LibTestInstantTest.dll 等）
核对了未实现功能的实现路径：

- **抢答竞赛**：已实现（见上）。
- **调查**：实际是 `LibTestInstantTest.dll` 的即时问答/问卷，走 `LibTestNet.dll` 的
  `QCMD/QBLK/QDAT` 测验命令与题目文件传输，需要继续逆向其题目文件格式和完整状态机。
- **考试/答题卡**：`LibTestCenter.dll` + `LibTestNet.dll`，涉及试卷/答题卡文件、答题数据
  分片与评分流程，协议体量较大。
- **文件分发/收集**：`LibFileCast.dll` / `LibFileRecv.dll` 使用 `LibNET30.dll` 的可靠组播
  （`RMCreateSender/RMCreateReceiver/FrameAssembler`）与独立文件协议，尚未在 Python 中重写。
- **共享白板网络广播**：`LibShareBoard.dll` 使用 COMD 命令加 `LibNET30` 可靠组播传输画布数据。
- **屏幕广播/语音广播/网络影院/视频直播**：依赖 `LibProjector.dll`、`LibDeskMonitor.dll`、
  `LibVoice10.dll`、可靠的音视频采集/编码/组播链路，本轮未实现。

这些功能继续保留原版按钮与下拉菜单，并在点击时明确告知未实现。

## 免责声明

使用本项目前请阅读完整版 [DISCLAIMER.md](DISCLAIMER.md)。核心要点：

- 本项目是独立第三方协议学习与教学研究项目，与极域 / Mythware 官方无隶属、合作、授权或背书关系，相关商标、软件著作权与界面设计权归各自权利人所有；
- 仅限在已取得设备所有人、课堂 / 网络管理者及所有受影响使用者明确同意的环境中，用于合法授权的教学、协议学习与安全研究，严禁未经授权的监控、控制、干扰、作弊或侵犯隐私；
- 软件按“现状”提供，不保证功能完整、协议兼容、无错误或不中断；界面“演示”功能不代表已实现完整协议；
- 在适用法律允许的最大范围内，作者与贡献者不对使用或误用造成的损失承担责任；Python、Pillow、FFmpeg、Tkinter 等第三方组件按各自许可提供；
- 开始使用、下载或分发即视为已阅读并同意完整免责声明；如不同意，请立即停止使用并删除相关文件。本声明不构成法律意见。
