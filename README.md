# Gemini Direct

在 Windows AGY 中使用 Gemini 网页账号聊天、查看本地项目、规划和修改代码的独立 MCP App。Python 服务只使用标准库；界面、历史、文件预览、改动 Review 和浏览器工具由本项目提供，推理由独立的 Gemini Web API 后端提供。

![Gemini Direct 对话与文件差异预览](docs/images/workspace.png)

**界面示例预览**：截图中的对话、文件差异和命令输出为合成数据。更多界面与操作见 [使用截图](docs/SCREENSHOTS.md)。

**Gemini 网页账号承担推理额度。** AGY 提供界面与本地工具宿主，Gemini Direct 页面不发起 AGY 原生模型回合。MCP 是调用通道，没有独立额度。网页接口没有可靠的剩余额度字段，模型列表和用量统计不能换算成剩余额度。

## 运行组合

以下组合在原运行环境中经过实际验证；拆分后的仓库需要按下方命令重新验证，不能把原环境验证当作任意版本的兼容保证。

| 组件 | 已验证组合 | 用途 |
| --- | --- | --- |
| 宿主 | Windows AGY 2.39 | MCP App 界面、插件入口 |
| 应用进程 | WSL Ubuntu 20.04，Python 3.10 | MCP stdio 服务、本地文件和会话 |
| 项目运行器 | AGY CLI 1.5.28，`~/.local/bin/agy.bin` | Plan、Auto、Accept edits 项目任务 |
| Windows 互操作 | PowerShell、Windows Chrome | 文件夹选择器、独立浏览器页面 |
| 推理后端 | Docker 中的 `gemini-web-to-api`，固定基线及补丁 | Gemini 网页登录、流式回答、工具调用 |
| 可选本地工具 | WSL 中的 Git、项目所需测试/构建工具 | 分支、改动检查、允许的项目命令 |

纯聊天不需要项目 CLI。普通聊天和浏览器工具需要 `/openai/v1/models` 与 `/openai/v1/chat/completions`；项目任务还需要**同一主机的 `/gemini` 原生兼容接口**。只有 OpenAI 接口的后端不足以运行项目任务。

本项目不分发 AGY、CLI、Chrome 或 Docker。宿主需要支持 MCP Apps；直接双击 HTML 不能替代宿主。新版本宿主、CLI 和其他操作系统尚需独立验证。

## 安装

1. 将仓库放在 Windows 路径，例如 `D:\projects\gemini-direct`。在 WSL 中对应 `/mnt/d/projects/gemini-direct`。确认 WSL Python 为 3.10 或更新版本，Windows 已安装 AGY 和 Chrome。需要项目任务时，单独安装 AGY CLI 1.5.28 到 WSL 的 `~/.local/bin/agy.bin`，确保可执行。
2. 按 [后端部署说明](backend/README.md) 构建固定基线及补丁，在回环地址提供 API。全新安装推荐 Docker 直接绑定 `127.0.0.1:4981`。实际环境的 `/snap/bin/docker` 需要在 WSL HOME 存放后端材料；后端说明提供独立步骤，应用仍可留在 D 盘。在应用实际使用的 WSL 发行版中检查：

   ```bash
   curl --fail http://127.0.0.1:4981/openai/v1/models
   ```

   模型列表必须来自有效 Gemini 网页会话；HTTP 可连接并不等于推理已认证。
3. 在 WSL 中复制本机配置：

   ```bash
   cd /mnt/d/projects/gemini-direct
   cp config/accounts.example.json config/accounts.json
   chmod 600 config/accounts.json
   ```

   配置示例不包含 Cookie；Cookie 只进入后端本机 `.env` 或受保护的持久卷。

   ```json
   {
     "accounts": {
       "account1": {
         "label": "Gemini account",
         "base_url": "http://127.0.0.1:4981/openai/v1",
         "supports_images": false
       }
     }
   }
   ```

4. 在 Windows PowerShell 运行安装器。先预览生成结果，再安装：

   ```powershell
   Set-Location D:\projects\gemini-direct
   .\scripts\install.ps1 -DryRun
   .\scripts\install.ps1
   ```

   默认使用 WSL 默认发行版和用户。多发行版或自定义路径可显式指定：

   ```powershell
   .\scripts\install.ps1 -Distribution Ubuntu-20.04 -LinuxUser your-linux-user `
     -ConfigPath D:\projects\gemini-direct\config\accounts.json `
     -OutputDirectory "$env:USERPROFILE\.gemini\config\plugins\gemini-web-direct"
   ```

   安装器根据当前 Windows/WSL 路径生成插件配置，并同步项目与 Plan 两份 agent manifest。已有不同内容时检查提示及备份，再使用 `-ForceAgentManifests` 明确更新本机 manifest；具体行为见 [运行说明](docs/RUNTIME.md)。不要把生成的本机配置提交到仓库。
5. 在 AGY 插件管理页加载或启用安装目录，然后在左侧 **Plugins 分组 → Gemini Direct** 打开。已有插件安装时可通过 **Installed → Gemini Direct → MCP → gemini_direct → Restart** 重新启动，再打开页面。

MCP 服务入口如下，由宿主启动并展示界面；它是 stdio 服务，不是独立 HTTP 网页服务器：

```bash
python3 app/gemini_mcp.py --config config/accounts.json --app-only
```

## 使用

发送问题时 Enter 发送、Shift+Enter 换行；模型菜单以账号实时返回为准。Ctrl+K 搜索历史，可以重命名、归档、导出，编辑旧问题或从回答创建会话分支。

选择 **Select project** 后输入 `D:\projects\demo`，或使用 Windows 文件夹选择器。WSL 将直接操作对应的 `/mnt/d/projects/demo`，修改会出现在原目录。`@` 引用文件，`/` 准备常用任务；Git 项目可查看并切换本地分支。未选择项目时，问题开头的明确本地文件或目录路径也可建立项目范围，含空格的路径用引号包住。

| 模式 | 当前权限与行为 |
| --- | --- |
| Auto | 读写当前项目，运行允许的测试、构建、lint、typecheck 命令 |
| Accept edits | 与 Auto 使用相同项目权限，自动接受文件修改 |
| Plan | 只读、分析和生成方案，不写文件、不执行命令 |

推理强度不改变权限。Auto 和 Accept edits 共用项目 manifest，Plan 使用独立只读 manifest。原生命令审批与 Turbo 未接入此后端；被拒绝的必要操作会使任务明确失败。

**Overview** 打开独立概览；工作区的 **New Tab** 按需打开 Files、Review、Terminal、Browser 或文件预览。Review 展示实际采集的改动，采集不完整时应结合 Git 差异检查。Terminal 是任务命令与输出记录，尚无任意命令输入或交互终端。

Browser 使用独立 Windows Chrome 页面，支持截图画面、点击、滚动、输入及对话中的浏览器工具。它不嵌入宿主私有 WebView，不继承日常 Chrome 登录资料。项目任务可通过“添加网页上下文”读取网页文本。图片能力按账号配置；示例 `supports_images: false`，不能仅因浏览器能截图就认定账号支持图片推理。

## 配置、升级与排错

历史默认保存在 WSL `~/.local/share/gemini-web-direct`，目录 0700、记录 0600；`--data-dir` 可改变位置。草稿与浏览器页面不跨页面/服务重启保存。完整配置位置、manifest 更新、回环代理和常见故障见 [RUNTIME.md](docs/RUNTIME.md)。

更新应用后重新运行安装器，并同步**两份** agent manifest；只更新 Plan 会留下 Auto/Accept edits 的旧配置。更新后端时保持 [固定基线和补丁](backend/README.md) 匹配，不要假定上游最新版本等价。重启前等待或停止当前任务。

自动续期每 60 分钟尝试轮换并校验 Gemini 会话，聊天响应中的 Cookie 也会更新到后端持久存储。它需要有效登录态，不能恢复被 Google 撤销的会话。模型列表为空或生成认证失败时，在 Gemini 网页确认登录可用后，仅在本机更新后端凭据。

## 验证

从仓库根目录执行，不需要真实模型请求：

```bash
PYTHONPATH=app:app/tests python3 -m unittest discover -s app/tests
node --test app/tests/*.js
python3 -m compileall -q app
python3 -m unittest discover -s tests
```

Windows Chrome 集成检查单独启用，要求可用的 Windows 互操作与 Chrome：

```bash
GEMINI_BROWSER_NATIVE_TESTS=1 PYTHONPATH=app:app/tests python3 -m unittest discover -s app/tests -p 'test_gemini_browser.py'
```

宿主加载、Cookie 认证、真实流式聊天和项目写入需要额外实机验证，单元测试不能证明这些外部组件可用。先在临时项目执行只读 Plan，再验证 Auto 的文件修改和原有测试。

本次独立副本已完成：148 项应用 Python 用例（其中 Windows Chrome 集成用例留作
单独实机运行）、99 项原有前端用例与2项新装饰生命周期用例、14 项安装器/代理用例；
Windows PowerShell DryRun 配置矩阵、固定基线补丁应用检查、两份 Compose 配置检查
均通过。1200px和640px模拟宿主预览无运行错误或横向溢出，独立标签关闭交互通过。
新副本尚未执行真实插件安装或启动新的后端容器。

## 仓库范围与许可

`app/` 是六个 Python 模块及界面资源，`config/` 提供合成账号样例，`plugin/` 和 `scripts/` 负责本机安装，`backend/` 提供独立后端的部署模板与固定基线补丁。应用不导入后端 Go 源码。

公开版采用项目自己的标识与装饰实现，保留界面与本地工具能力。Google Sans 和 Material 图标分别保留 OFL 与 Apache 2.0 许可；详情见 `THIRD_PARTY_NOTICES.md` 和 `licenses/`。后端补丁来源与上游 MIT 许可见后端说明。

不要提交真实 `accounts.json`、`.env`、Cookie、聊天历史、附件、项目任务记录、Chrome 临时 profile、日志、安装备份或机器生成的 MCP 配置。本目录是独立仓库内容；是否发布到 GitHub、可见性与远程地址由仓库维护者决定。
