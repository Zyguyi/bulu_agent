# Yong Agent

A local bridge service that receives messages from **DingTalk**, **FeiShu**, and **WeChat Work**, dispatches coding tasks to the **Cursor CLI agent**, and sends results back.

## Architecture

```
DingTalk Robot ──(WebSocket stream)──┐
                                     │
FeiShu Robot ───(WebSocket long)─────┼──▶ Task Manager ──▶ Cursor CLI Agent
                                     │          │
WeChat Work App ──(HTTP callback)────┘          └──▶ Reply back to platform
```

- **DingTalk** uses the `dingtalk-stream` SDK (Stream Mode). No public URL or tunnel needed.
- **FeiShu** uses the `lark-oapi` SDK (WebSocket long connection). No public URL or tunnel needed.
- **WeChat Work** uses HTTP callbacks via FastAPI. Requires a tunnel (ngrok / cloudflared) to receive callbacks.
- **Cursor Agent** is invoked via the `cursor agent` CLI in headless, non-interactive mode.

## Prerequisites

| Requirement | How to get it |
|---|---|
| Python 3.10+ | [python.org](https://www.python.org/downloads/) |
| Cursor CLI | `curl https://cursor.com/install -fsS \| bash` (or install from Cursor IDE settings) |
| Cursor API key | Cursor IDE → Settings → API Key |
| DingTalk app | [open.dingtalk.com](https://open.dingtalk.com) → Create Enterprise Internal App → Enable Robot |
| FeiShu app | [open.feishu.cn](https://open.feishu.cn) → Create Enterprise App → Enable Robot |
| WeChat Work app | [work.weixin.qq.com](https://work.weixin.qq.com) → App Management → Create App |
| Tunnel (WeChat only) | [ngrok](https://ngrok.com) or [cloudflared](https://developers.cloudflare.com/cloudflare-one/connections/connect-apps/) |

## Quick Start

### Option A: pip install (recommended)

```bash
# From a local clone
git clone https://github.com/yong-agent/bulu-agent.git
cd bulu-agent
pip install .

# Or directly from GitHub
pip install git+https://github.com/yong-agent/bulu-agent.git
```

Then run the setup wizard and start the service:

```bash
bulu setup    # interactive configuration wizard
bulu run      # start the agent service
```

### Option B: One-liner install (PowerShell)

```powershell
.\install.ps1
```

This will install the package and launch the setup wizard automatically.

### Option C: Manual configuration

#### 1. Install

```bash
pip install .
```

#### 2. Create configuration

```bash
cp config.example.yaml config.yaml
```

Edit `config.yaml` with your credentials:

```yaml
cursor:
  api_key: "your-cursor-api-key"
  workspace: "c:\\Git\\my-project"      # default workspace for tasks
  timeout_seconds: 300

dingtalk:
  enabled: true
  client_id: "your-dingtalk-client-id"
  client_secret: "your-dingtalk-client-secret"

feishu:
  enabled: true
  app_id: "your-feishu-app-id"
  app_secret: "your-feishu-app-secret"

wechat_work:
  enabled: false                         # set true when ready
  corp_id: "your-corp-id"
  agent_id: 1000002
  secret: "your-secret"
  token: "your-callback-token"
  encoding_aes_key: "your-aes-key"

server:
  host: "0.0.0.0"
  port: 8080
```

You can also set credentials via environment variables (they override `config.yaml`):

```
CURSOR_API_KEY, CURSOR_WORKSPACE
DINGTALK_CLIENT_ID, DINGTALK_CLIENT_SECRET
FEISHU_APP_ID, FEISHU_APP_SECRET
WECHAT_CORP_ID, WECHAT_SECRET, WECHAT_TOKEN, WECHAT_ENCODING_AES_KEY
```

### 3. Run the service

```bash
bulu run
```

## Platform Setup Details

### DingTalk

1. Go to [open.dingtalk.com](https://open.dingtalk.com) and sign in.
2. Create a new **Enterprise Internal Application**.
3. Under **Application Capabilities**, enable **Robot**.
4. Copy the **Client ID** and **Client Secret** into `config.yaml`.
5. In a DingTalk group, add the robot. When someone @mentions the robot with a message, the task is sent to the Cursor agent.

No public URL is needed -- the `dingtalk-stream` SDK connects outbound via WebSocket.

### FeiShu

1. Go to [open.feishu.cn](https://open.feishu.cn) and sign in.
2. Click **Create Custom App** (创建企业自建应用).
3. Under **Application Capabilities**, add the **Robot** (机器人) capability.
4. Go to **Event Subscriptions** (事件订阅):
   - Select **Use long connection to receive events** (使用长连接接收事件).
   - Add the `im.message.receive_v1` event.
5. Go to **Permissions & Scopes** (权限管理) and grant:
   - `im:message` (read and send messages)
   - `im:message:send_as_bot` (send messages as bot)
6. **Publish** a version of the app (create a version and submit for review, or self-approve for internal apps).
7. Copy the **App ID** and **App Secret** from the app's **Credentials** page into `config.yaml`.
8. Add the robot to a FeiShu group chat. When someone @mentions the robot, the task is sent to the Cursor agent.

No public URL is needed -- the `lark-oapi` SDK connects outbound via WebSocket long connection.

### WeChat Work

1. Sign in to [work.weixin.qq.com](https://work.weixin.qq.com) admin console.
2. Go to **App Management** → **Create App**.
3. Under **Receive Messages**, set the callback URL to your tunnel address:
   ```
   https://your-tunnel-domain.ngrok.io/wechat/callback
   ```
4. Note down **Token** and **EncodingAESKey** (auto-generated), plus your **Corp ID**, **Agent ID**, and **Secret**.
5. Fill these into `config.yaml`.

#### Starting a tunnel

With ngrok:

```bash
ngrok http 8080
```

With cloudflared:

```bash
cloudflared tunnel --url http://localhost:8080
```

Use the generated public URL as the callback URL in step 3.

## How It Works

1. You send a message to the DingTalk / FeiShu robot or WeChat Work app (e.g., *"Add a login page to the React app"*).
2. The service receives the message, queues it, and acknowledges receipt.
3. The task manager invokes the Cursor CLI agent:
   ```
   cursor agent -p --force --trust --output-format text --workspace <path> "Add a login page..."
   ```
4. When the agent finishes, the result is sent back to the chat as a reply.

## Project Structure

```
yong-agent/
├── pyproject.toml               # Package metadata & dependencies
├── install.ps1                  # One-liner installer (PowerShell)
├── config.example.yaml          # Config template
├── config.yaml                  # Your config (gitignored)
├── requirements.txt             # Dev convenience (optional)
├── bulu/                        # Python package
│   ├── __init__.py
│   ├── cli.py                   # CLI entry point (bulu run / bulu setup)
│   ├── config.py                # Config loader
│   ├── server.py                # FastAPI app
│   ├── tui.py                   # Rich TUI (banner + logs)
│   ├── models/
│   │   └── schemas.py           # Pydantic data models
│   ├── executor/
│   │   ├── cursor_agent.py      # Cursor CLI subprocess wrapper
│   │   └── task_manager.py      # Async task queue
│   └── platforms/
│       ├── base.py              # Abstract adapter
│       ├── dingtalk.py          # DingTalk Stream adapter
│       ├── feishu.py            # FeiShu WebSocket adapter
│       └── wechat_work.py       # WeChat Work HTTP adapter
├── data/                        # Persisted state (gitignored)
└── .gitignore
```
