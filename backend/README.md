# Gemini Web 后端

Gemini Direct 应用与推理后端独立。此目录提供固定上游基线的补丁和 Docker 部署模板，不打包真实账号凭据。

## 复用已有服务

如果已有服务在应用所在 WSL 环境的 `http://127.0.0.1:4981` 可用，先核验接口，直接将 `config/accounts.json` 的 `base_url` 指向 `http://127.0.0.1:4981/openai/v1`。不必启动第二个占用相同端口的容器。

普通聊天需要 OpenAI 兼容的模型列表及流式聊天接口；项目任务还需要 `/gemini/v1beta/models`、对应模型的 `generateContent` / `streamGenerateContent` 与工具调用。CLI 从账号地址的同一主机派生 `/gemini`，设置 `GOOGLE_GEMINI_BASE_URL`。只有 `/openai/v1` 的通用代理不满足项目运行器要求。

## 从固定基线构建

上游：[ntthanh2603/gemini-web-to-api](https://github.com/ntthanh2603/gemini-web-to-api)，基线提交为 `2fd4549d4118017ab5bc8917eb5a246954f5c016`。`patches/current-gemini-support.patch` 必须应用到此提交；不保证适用于最新上游。上游采用 MIT 许可，补丁文件保留来源说明，源码检出保留上游 LICENSE。

在 WSL 的 Gemini Direct 仓库根目录执行：

```bash
git clone https://github.com/ntthanh2603/gemini-web-to-api.git backend/upstream
git -C backend/upstream checkout --detach 2fd4549d4118017ab5bc8917eb5a246954f5c016
git -C backend/upstream apply --check ../patches/current-gemini-support.patch
git -C backend/upstream apply ../patches/current-gemini-support.patch
cp backend/.env.example backend/.env
chmod 600 backend/.env
```

仅在本机编辑 `backend/.env`，填写自己有效 Gemini 网页请求的完整 Cookie header 值。不要把 `Cookie:` 名称、真实 Cookie 或 `.env` 发到聊天、日志、issue 或 Git。`GEMINI_AUTH_USER` 要匹配当前网页的账号槽位，示例为 `0`。

```dotenv
PORT=4981
LOG_LEVEL=info
GEMINI_COOKIES=<在本机填写完整 Cookie 值>
GEMINI_AUTH_USER=0
GEMINI_REFRESH_INTERVAL=60
GEMINI_TEMPORARY=false
GEMINI_MAX_RETRIES=3
GEMINI_FIRST_RESPONSE_TIMEOUT_SECONDS=180
GEMINI_STREAM_IDLE_TIMEOUT_SECONDS=60
```

可选请求节奏配置为 `GEMINI_MAX_CONCURRENT=1`、`GEMINI_CONCURRENCY_WAIT_SECONDS=120`、`GEMINI_MIN_GAP_MS=1500`、`GEMINI_MAX_GAP_MS=4000`；以模板及补丁实际支持的变量为准。不要用增加并发来处理网页账号限流。

```bash
docker compose -f backend/compose.yaml build
docker compose -f backend/compose.yaml up -d
docker compose -f backend/compose.yaml logs --tail=80
curl --fail http://127.0.0.1:4981/openai/v1/models
```

构建上下文为 `backend/upstream`，镜像标签为 `gemini-web-to-api:local-native`。默认模板直接绑定 `127.0.0.1:4981`，不需要代理。需从 Windows 和应用所在 WSL 发行版分别确认回环访问；WSL/Docker 网络配置不同可能改变可达性。

## Snap Docker：在 WSL HOME 构建

原运行环境的 Docker CLI 位于 `/snap/bin/docker`，后端也存放在 WSL HOME。Snap 可能看不到宿主 `/tmp`，并限制 Windows `/mnt/d` 上的构建上下文或绑定路径。上面的仓库内构建方式适用于 Docker Desktop 或不受这些限制的 Engine；使用 Snap 时，将后端材料放到 WSL HOME。应用和插件仍可留在 `D:\projects\gemini-direct`。

从应用仓库根目录执行：

```bash
GEMINI_BACKEND_DIR="$HOME/projects/gemini-direct-backend"
mkdir -p "$GEMINI_BACKEND_DIR/patches"
cp backend/compose.yaml backend/compose.reference.yaml backend/.env.example "$GEMINI_BACKEND_DIR/"
cp backend/patches/current-gemini-support.patch "$GEMINI_BACKEND_DIR/patches/"
git clone https://github.com/ntthanh2603/gemini-web-to-api.git "$GEMINI_BACKEND_DIR/upstream"
git -C "$GEMINI_BACKEND_DIR/upstream" checkout --detach 2fd4549d4118017ab5bc8917eb5a246954f5c016
git -C "$GEMINI_BACKEND_DIR/upstream" apply --check ../patches/current-gemini-support.patch
git -C "$GEMINI_BACKEND_DIR/upstream" apply ../patches/current-gemini-support.patch
cp "$GEMINI_BACKEND_DIR/.env.example" "$GEMINI_BACKEND_DIR/.env"
chmod 600 "$GEMINI_BACKEND_DIR/.env"
```

仅在本机编辑该目录下的 `.env`，按前文配置自己的 Cookie 和账号槽位，再运行：

```bash
docker compose -f "$GEMINI_BACKEND_DIR/compose.yaml" config --quiet
docker compose -f "$GEMINI_BACKEND_DIR/compose.yaml" build
docker compose -f "$GEMINI_BACKEND_DIR/compose.yaml" up -d
```

后续维护命令也使用这个 Compose 路径。`config --quiet` 验证配置结构，不证明镜像已构建或服务已启动；不要输出包含 Cookie 的完整展开配置。

## 已验证的代理组合

原环境使用 Docker 绑定 `127.0.0.2:4981`，再由 socat 转发 `127.0.0.1:4981`。`compose.reference.yaml` 保留此组合供需要兼容既有部署时使用：

```bash
docker compose -f backend/compose.reference.yaml build
docker compose -f backend/compose.reference.yaml up -d
socat TCP4-LISTEN:4981,bind=127.0.0.1,reuseaddr,fork TCP4:127.0.0.2:4981
```

仓库还提供标准库代理 `scripts/loopback_proxy.py`，用法见 `python3 scripts/loopback_proxy.py --help`。代理需要持续运行；不要同时启动直接绑定模板和代理模板。账号配置继续使用 `127.0.0.1`，应用不直接接受 `127.0.0.2` 作为账号主机。

## 登录与维护

补丁支持自动 Gemini 会话续期与 Cookie 持久化。此模板明确设为每 **60 分钟**尝试轮换并校验，覆盖上游的 1440 分钟默认值；聊天响应的新 Cookie 也会接收。启动日志 `Automatic Gemini session refresh enabled` 可确认实际间隔。容器重启复用受保护卷中的会话；不要公开或删除该卷来排查普通网络问题。

续期不能恢复已被 Google 撤销、退出或要求重新登录的会话。模型列表为空或生成认证失败时，先在 Gemini 网页确认账号能正常聊天，再在本机更新 `.env` 并重建容器配置：

```bash
docker compose -f backend/compose.yaml up -d --force-recreate
```

Google Analytics 或其他 Google 日志接口返回 200/204 不证明 Gemini 推理已认证。图片接口也需按账号单独验证；当前应用样例关闭图片能力。

升级时保留本机 `.env` 和持久卷，检查新补丁声明的基线，在干净检出上 `git apply --check` 后构建。不要对已打补丁的目录重复应用补丁。先等待或停止活动任务，再切换容器。`docker compose down` 不加 `-v` 可保留持久卷。

API 健康检查不发起模型回合，但成功模型列表不能代替真实流式聊天与项目工具调用验证。构建和测试记录应分别说明后端编译、接口可达性、Cookie 认证和真实模型任务，不能互相替代。
