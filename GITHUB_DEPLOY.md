# GitHub Pages 部署说明

## 你的新仓库

- 仓库：`win363639-ui/jiyuteachergui`
- 仓库地址：<https://github.com/win363639-ui/jiyuteachergui>
- 最终网页地址：<https://win363639-ui.github.io/jiyuteachergui/>
- 上传网页文件：<https://github.com/win363639-ui/jiyuteachergui>
- 新建 Release：<https://github.com/win363639-ui/jiyuteachergui/releases/new>
- Pages 设置：<https://github.com/win363639-ui/jiyuteachergui/settings/pages>

新仓库刚创建时是空的，需要先把网页文件上传到仓库根目录。

这是普通项目仓库，不是 `用户名.github.io` 用户主页仓库，所以网页地址带有仓库名：

```text
https://win363639-ui.github.io/jiyuteachergui/
```

旧的 `win363639-ui/win363639-ui.github.io` 仓库及其 Release 不再用于本项目；新仓库需要重新创建 Release。

## 为什么不能把 Python 安装包直接上传到仓库

GitHub 网页端上传代码文件时，单个文件不能超过 **25 MB**。项目里：

- `downloads/python-3.9.11.exe` 约 **26.7 MB**
- 完整包如果包含 Python 安装包也会超过 25 MB

所以 **Python 安装包必须放在 Releases 附件中**。GitHub Releases 的单个附件上限远大于 25 MB。网页按钮会使用 Releases 直链，点击后直接下载，不会跳转到 python.org 官网页面。

## 上传网页文件到新仓库

本地的 `JiYuTeacherGUI/` 文件夹中是准备好上传的网页文件，总计约 2 MB，**不包含** Python 安装包：

```text
index.html
README.md
README_GUI.md
GITHUB_DEPLOY.md
DISCLAIMER.md
DISCLAIMER.docx
LICENSE
.gitignore
teacher_gui.py
启动图形界面.bat
安装依赖.bat
requirements.txt
preview/
JiYuTeacherGUI.zip
```

操作：

1. 打开 <https://github.com/win363639-ui/jiyuteachergui>。
2. 点击顶部的 **代码** 标签。
3. 点击 **Add file** → **Upload files**。
4. 把 `JiYuTeacherGUI/` 文件夹**里面的全部内容**拖进去（包括 `preview/` 文件夹）。
5. 确认 `index.html` 位于仓库根目录；不要把整个 `JiYuTeacherGUI` 作为子文件夹上传。
6. 点击 **Commit changes**。

确认仓库里没有超过 25 MB 的文件。

## 把 Python 安装包上传到新仓库的 Releases

1. 打开 <https://github.com/win363639-ui/jiyuteachergui/releases/new>。
2. **Choose a tag**：输入标签，例如 `v1.0.0`（也可以继续用 `jiyu`），创建标签。
3. 填写 Release 标题，例如 `v1.0.0`。
4. 在附件上传区域上传本地文件：

   ```text
   /Users/yanben/Desktop/fankong/downloads/python-3.9.11.exe
   ```

   **附件文件名必须保持为 `python-3.9.11.exe`**，不要改名。
5. 点击 **Publish release**。

新仓库发布 Release 后，配套的 Python 直链就是：

```text
https://github.com/win363639-ui/jiyuteachergui/releases/latest/download/python-3.9.11.exe
```

网页里的 `index.html` 已经填好这个地址，部署到 GitHub Pages 后点击“直接下载 Python 3.9.11”就会直接下载文件。

> 提示：`https://github.com/win363639-ui/jiyuteachergui/releases/tag/v1.0.0/python-3.9.11.exe` 是 Release 网页地址，不是下载地址；真正的附件下载地址必须使用 `/releases/download/...` 或在最新版中使用的 `/releases/latest/download/...`。

## 开启 GitHub Pages

打开 <https://github.com/win363639-ui/jiyuteachergui/settings/pages>，然后：

- **Source**：`Deploy from a branch`
- **Branch**：`main`
- **目录**：`/ (root)`
- 点击 **Save**

等待 1～2 分钟，然后访问：

```text
https://win363639-ui.github.io/jiyuteachergui/
```

检查以下内容：

- 页面能打开，图片显示正常；
- 点击“直接下载 Python 3.9.11”会直接下载安装包；
- 下载区中的 `.zip`、批处理文件、README、DISCLAIMER 等链接能正常下载。

## 如果不在 GitHub Pages 上使用

`index.html` 中已经固定写入了新仓库的 Releases 地址：

```js
var PYTHON_RELEASE_URL_OVERRIDE = 'https://github.com/win363639-ui/jiyuteachergui/releases/latest/download/python-3.9.11.exe';
```

本地打开页面时会保留相对地址 `downloads/python-3.9.11.exe`，直接使用本地安装包；部署到 GitHub Pages 或自定义公网域名后才会切换到 Release 地址。请确保公网部署时 Release 已发布，并且附件名保持为 `python-3.9.11.exe`；否则公网下载会返回 404。

## 注意

- 仓库和 Releases 建议公开，否则下载链接可能需要先登录 GitHub。
- 每次发布新版本时，把 `latest` 指向最新 Release 即可继续使用同一直链。
- 上传顺序不影响最终结果：可以先把文件上传到仓库，再创建 Release；也可以反过来。
