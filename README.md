# 极域教师端模拟器 · 图形界面版

[![MIT License](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB.svg)](https://www.python.org/)
[![GitHub Pages](https://img.shields.io/badge/Web-GitHub%20Pages-2ea44f.svg)](https://win363639-ui.github.io/jiyuteachergui/)

依据极域课堂管理系统软件 V6.0 2016 豪华版界面风格，为 `teacher_sim` 编写的图形化教师端模拟器。保留原有 UDP / TCP 协议引擎，用按钮、窗口和列表完成学生发现、屏幕监视、远程命令、黑屏解锁、讨论、分组教学与抢答问答。

> **免责声明**：本项目是独立第三方协议学习与教学研究项目，与极域 / Mythware 官方无任何隶属、合作、授权或背书关系。仅限在取得合法授权的环境中用于教学、协议学习和安全研究，严禁未经授权的监控、控制或干扰。使用前请务必阅读 [DISCLAIMER.md](DISCLAIMER.md)。

**已入驻爱发电**

## 界面预览

![主界面](preview/main.png)

| 共享白板 | 详细信息列表 |
| --- | --- |
| ![共享白板](preview/whiteboard.png) | ![详细信息列表](preview/main_list.png) |

更多截图见 [preview/](preview/) 与 [项目网页](https://win363639-ui.github.io/jiyuteachergui/)。

## 功能状态

| 功能 | 状态 | 说明 |
| --- | --- | --- |
| 学生发现与登录 | 已实现 | OONC / NANC / CANC 宣告与 LOGI 登录握手 |
| 屏幕监视 / 连续观看 / 远程控制 | 已实现 | LANT/TNAL 缩略图、TCP/UMSP H.264、MCMD 键鼠输入 |
| 远程命令 | 已实现 | COMD 事务与 MESS 上报：运行、打开、进程/窗口、电源 |
| 黑屏安静 / 解锁 | 已实现 | MESS + COMD 双路径，可配置自动解锁与提示文字 |
| 讨论 | 已实现 | MESS 聊天消息发送与接收记录 |
| 抢答竞赛 / 问答 | 已实现 | CResponse 事务：RPAN / RPAA / RPAR 与固定 GUID |
| 共享白板 | 本地实现 | 本地绘制、清空与保存；网络广播尚未接入 |
| 考试 | 本地网页实现 | 创建本地试卷，学生用浏览器答题；自动/手动评分与 CSV 导出。不兼容极域官方考试协议 |
| 调查 / 文件分发 / 文件收集 | 界面演示 | 保留原版按钮与菜单，协议尚未接入 |
| 屏幕广播 | 界面演示 | 激活后才能进入主界面；屏幕广播协议本身尚未实现 |
| 语音广播 / 网络影院 / 视频直播 | 界面演示 | 保留原版入口，点击后提示未实现 |

## 本地网页考试

“考试”功能采用**本地网页考试**实现，不依赖极域官方学生端，也不读取官方 `.qiz` 试卷：

- 点击“考试 → 新建试卷...”，可创建包含单选题、多选题、判断题、填空题和问答题的本地试卷。
- 点击“考试 → 开始考试...”，选择试卷并启动临时 HTTP 服务；学生在同一局域网内用浏览器打开教师机网址答题。
- 教师机默认监听 TCP `8765`（被占用时自动尝试后续端口）；如果系统防火墙提示，请允许该端口入站。
- 开始考试后可以查看学生答题/提交状态，停止考试后给选中学生评分（选择题/判断题/填空题自动评分，问答题可手动评分），并导出 CSV 成绩。
- 试卷保存在 `exams/`，考试结果自动保存到 `exams/results/`；如果程序目录不可写，会改用用户目录 `~/.jiyu_teacher_exams/`。
- 这是一种独立的本地考试方案，**不支持**极域官方学生端的考试界面、官方 `.qiz` 试卷和官方答题卡。

## 软件激活

- 首次启动时，未激活会隐藏主界面，只显示软件激活窗口；关闭激活窗口会退出程序。
- 输入管理员发放的激活码（`JY-XXXX-XXXX-XXXX-XXXX`），客户端会将激活码与设备码绑定并联网校验。
- 激活验证通过后才会显示主界面并可使用全部功能；在另一台设备上使用同一个激活码会受设备上限限制。
- 每次启动都会向激活服务器在线验证；网络不可用、验证失败、激活码被停用或设备激活被撤销时，无法进入主界面。
- 激活状态保存在用户目录 `~/.jiyu_teacher_activation/state.json`；删除该文件会生成新的设备码。
- 当前版本的“屏幕广播”仍为界面演示，激活后仍需等待后续版本实现真实屏幕广播协议。

## 快速开始

### 1. 准备 Python

Windows 用户可下载随项目发布的 Python 3.9.11 安装包（自带 Tkinter）：

- 本地分发目录中的 `downloads/python-3.9.11.exe`；GitHub Pages 页面使用 [Releases](https://github.com/win363639-ui/jiyuteachergui/releases) 中的同名附件
- 安装时请勾选 **Add python.exe to PATH**
- macOS / Linux 需自行准备带 Tkinter 的 Python 3.9+

### 2. 获取项目

在仓库页面点击 **Code → Download ZIP**，或：

```bash
git clone https://github.com/win363639-ui/jiyuteachergui.git
cd jiyuteachergui
```

### 3. 安装依赖

Windows 下双击：

```text
安装依赖.bat
```

脚本会先配置清华 pip 镜像，再安装 `requirements.txt` 中的依赖。

### 4. 启动

```bat
启动图形界面.bat
```

或命令行启动：

```bat
python teacher_gui.py
```

只查看界面、不连接学生：

```bat
python teacher_gui.py --demo
```

> `--demo` 只注入示例学生，仍需先输入有效激活码并完成在线验证，才会显示主界面。

## 文件说明

| 文件 | 说明 |
| --- | --- |
| `teacher_gui.py` | 单文件主程序：协议引擎 + Tk 图形界面 |
| `安装依赖.bat` / `启动图形界面.bat` | Windows 安装依赖与启动脚本 |
| `requirements.txt` | Python 依赖列表 |
| `index.html` | 项目介绍与下载网页 |
| `preview/` | 界面预览截图 |
| `README_GUI.md` | 详细使用说明、协议说明与限制 |
| `GITHUB_DEPLOY.md` | GitHub Pages 部署说明 |
| `DISCLAIMER.md` / `DISCLAIMER.docx` | 完整版免责声明（Markdown / Word 一页版） |
| `JiYuTeacherGUI.zip` | 不含 Python 安装包的轻量完整包 |

## 项目网页

- GitHub Pages：<https://win363639-ui.github.io/jiyuteachergui/>
- 仓库地址：<https://github.com/win363639-ui/jiyuteachergui>

本地打开页面时，Python 下载按钮直接下载项目文件夹里的 `downloads/python-3.9.11.exe`；部署到 GitHub Pages（或自定义公网域名）时会自动切换为 Releases 直链。首次部署或发布新版本时，需要在 Releases 中上传 `python-3.9.11.exe` 附件。

## 开发与验证环境

- 主要运行环境：Windows + Python 3.9+（带 Tkinter）
- 开发与界面冒烟测试：macOS + Python 3.12 + Tk 8.6 + Pillow
- 日志默认输出到程序目录 `logs/`，也可在设置窗口中查看
- 图形界面使用自绘控件与 SVG 图标，不依赖外部图片资源

由于当前开发环境没有真实极域学生端，抢答竞赛、连续观看、远程控制等功能仍需要在 Windows + 真实学生端的隔离授权环境中联调确认。

## 免责声明与许可

- 使用前请阅读 [DISCLAIMER.md](DISCLAIMER.md)，其中说明独立第三方身份、合法授权范围、按“现状”提供、责任限制和第三方组件许可。
- 本项目源代码采用 [MIT License](LICENSE)。
- Python、Pillow、FFmpeg、Tkinter 等第三方组件适用其各自许可协议，不在本项目的 MIT 许可范围内。

**极域 / Mythware 及相关商标、界面设计权和软件著作权归各自权利人所有。本项目与官方无关。**
