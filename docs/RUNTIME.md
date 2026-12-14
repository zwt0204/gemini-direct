# 本机运行与排错

## 进程与推理路径

Windows AGY 2.39 加载插件后，通过 Windows/WSL 互操作启动 Python MCP stdio 服务。Python 3.10+ 服务使用标准库，在 WSL 中维护会话和项目边界。Windows Chrome 与 PowerShell 提供浏览器和文件夹选择器；项目命令在所选 WSL 发行版中运行。

纯聊天和浏览器工具请求 `http://127.0.0.1:4981/openai/v1`。项目任务启动 `~/.local/bin/agy.bin`（已验证 AGY CLI 1.5.28），将同主机的 `http://127.0.0.1:4981/gemini` 作为 `GOOGLE_GEMINI_BASE_URL`。网页账号提供推理，AGY 是界面和工具宿主。纯聊天可以不安装 CLI。

账号配置只接受 HTTP 回环主机 `localhost`、`127.0.0.1`、`::1`，不接受带用户名、密码、查询参数或片段的 URL。已验证组合是 IPv4 `127.0.0.1`。后端绑定与代理说明见 [backend/README.md](../backend/README.md)。

## 安装器与本机路径

Windows 示例仓库路径为 `D:\projects\gemini-direct`，WSL 路径为 `/mnt/d/projects/gemini-direct`。`scripts/install.ps1` 根据实际位置生成启动命令，不需要复制别人的 WSL 用户名、发行版或 MCP 配置。

| 参数 | 用途 |
| --- | --- |
| `-Distribution` | 指定 WSL 发行版；省略使用 WSL 默认值 |
| `-LinuxUser` | 指定 WSL 用户；省略使用该发行版默认用户 |
| `-ConfigPath` | 本机账号 JSON 的 Windows 路径 |
| `-OutputDirectory` | Windows 插件安装目录 |
| `-DryRun` | 在 Windows 临时目录生成可检查产物，不安装插件/agents、不创建账号配置 |
| `-ForceAgentManifests` | 备份并覆盖不同的本机 agent manifest |

默认插件目录为 `$env:USERPROFILE\.gemini\config\plugins\gemini-web-direct`。正常安装缺少账号配置时会复制 `config/accounts.example.json`；随后检查自己的地址与图片能力配置。不要把安装产物作为公共模板提交。

| 数据 | 位置 |
| --- | --- |
| 应用账号配置 | 仓库 `config/accounts.json`，或安装时指定的位置 |
| 聊天、项目任务与附件记录 | WSL `~/.local/share/gemini-web-direct` |
| Auto / Accept edits agent | WSL `~/.gemini/config/agents/gemini-web-project/agent.md` |
| Plan agent | WSL `~/.gemini/config/agents/gemini-web-plan/agent.md` |
| 后端初始凭据 | `backend/.env`，仅本机保存 |
| 后端续期 Cookie | Docker Compose 配置的受保护持久卷 |

应用支持 `--data-dir` 覆盖历史目录；历史目录权限为 0700、记录为 0600，原子保存。草稿只在当前页面中保留；浏览器页面与临时 Chrome profile 不跨服务重启恢复。

## 同步两份 agent manifest

Auto 和 Accept edits 共用 `app/gemini-project-agent.md`，Plan 使用 `app/gemini-plan-agent.md`。每次项目任务启动都检查本机内容与仓库版本。缺失文件可安装；不同文件会触发 `Project agent manifest differs`，任务在 CLI 启动前停止。

安装器同步两份 manifest，识别的旧项目版本会备份后升级；未知或自定义内容默认保留，显式使用 `-ForceAgentManifests` 才覆盖。检查安装器报告的备份路径，保留自定义内容的副本。仅 Plan 工作不证明 Auto 配置正确：原部署曾因项目 manifest 落后出现 Plan 正常而 Auto 启动失败。

从 WSL 仅同步 agents，也可使用独立脚本：

```bash
python3 scripts/install_agents.py --source-dir app \
  --agents-dir "$HOME/.gemini/config/agents" --dry-run
python3 scripts/install_agents.py --source-dir app \
  --agents-dir "$HOME/.gemini/config/agents"
```

需要覆盖未知差异时，审查内容和备份后加入 `--force`。更新仓库后重新运行安装器，确认两份配置均同步，再重启 MCP。旧失败轮保留在历史中，可重新生成该问题。

## 工具边界

Auto 与 Accept edits 可读写当前项目并执行允许的命令，Plan 不写文件、不执行命令；推理强度不改变这些权限。安装依赖、危险命令或超出允许范围的操作会被拒绝。临时验证项目应与真实工作目录分开。

Files 展示项目文件、文本附件与回答代码，Review 展示已采集的实际改动。快照受时间、数量和大小上限约束，出现部分采集提示时检查项目自身 Git diff。Terminal 记录已有任务的命令和输出，无交互 shell、分屏或任意命令输入。

Browser 用独立 Chrome 画面呈现网页，支持读取、点击、滚动和输入。每个会话有自己的临时页面，不继承日常浏览器登录资料；关闭页面或 MCP 服务会清理临时资源。隐藏工作区保留标签与页面。MCP App 不能嵌入 AGY 私有 WebView，原生 Downloads 和元素批注面板未接入。敏感登录/密码页面及元素不由浏览器工具操作。

图片能力来自账号，不来自 Chrome 截图能力。`supports_images: false` 会关闭相关入口；只有实际验证账号图片请求后才启用。文本附件受大小限制，以界面提示为准。

## 常见问题

| 现象 | 检查与恢复 |
| --- | --- |
| 插件入口缺失或 MCP 连接失败 | 检查安装路径、WSL Python 和配置；在 AGY 插件 MCP 菜单 Restart 后从 Plugins 分组重新打开 |
| 纯聊天正常，项目任务失败 | 核验 CLI 路径/版本、两份 manifest，以及同主机 `/gemini` 接口；OpenAI-only 后端不够 |
| `Project agent manifest differs` | 对比当前模式对应文件，用安装器同步两份配置；保留自定义内容备份 |
| `Invalid or unreadable account configuration` | 检查 JSON、文件权限和回环 HTTP 地址，不在账号 URL 放 Cookie |
| 模型列表为空或认证失败 | 在 Gemini 网页确认账号可聊天；在本机更新后端 Cookie/账号槽位，再重建容器配置 |
| 端口已占用或 WSL 无法连接 | 检查已有容器/代理，选择直接绑定或代理组合之一；从应用实际发行版执行 curl |
| Windows 文件夹选择器/Browser 失败 | 检查 Windows 互操作、PowerShell、Chrome；项目可改用明确目录路径 |
| 历史仍显示旧中断 | 刷新历史后重试；刷新本身不发起推理，停止只作用于当前窗口拥有的任务 |
| 首字等待很久 | 网页上游可能延迟，每次工具推理都会再次请求；检查真实阶段与后端超时日志，勿把等待当成已完成 |

自动续期按模板每 60 分钟尝试，不恢复撤销的登录。更新凭据仅在本机进行；服务日志不要输出 Cookie。保持 WSL、Docker 和需要的代理进程运行。原运行环境使用 `/snap/bin/docker`；若它无法访问 `/tmp` 或 `/mnt/d` 构建路径，将后端放到 WSL HOME，按[后端 staging 步骤](../backend/README.md)验证配置和构建，应用与插件仍可留在 Windows 项目目录。

## 升级与验证

先等待或停止活动任务，更新应用，运行安装器并检查两份 agents，再重启 MCP。后端更新遵循固定 SHA 与补丁，不直接跟随最新上游；保留 `.env` 和 Cookie 持久卷。

从仓库根目录验证应用：

```bash
PYTHONPATH=app:app/tests python3 -m unittest discover -s app/tests
node --test app/tests/*.js
python3 -m compileall -q app
```

原生 Windows Chrome 测试是可选独立检查：

```bash
GEMINI_BROWSER_NATIVE_TESTS=1 PYTHONPATH=app:app/tests python3 -m unittest discover -s app/tests -p 'test_gemini_browser.py'
```

这些测试不代表真实 Cookie、宿主或模型任务已经验证。安装器可先运行 `-DryRun` 检查生成路径；实机应依次检查插件加载、实时模型列表、普通流式聊天、临时项目只读 Plan、Auto 文件写入与现有测试，以及 Browser。记录实际组件版本和执行结果，避免将原环境验证当作新安装成功。
