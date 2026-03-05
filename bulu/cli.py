"""BuLu CLI -- unified entry point for the agent service and setup wizard."""
from __future__ import annotations

import argparse
import sys


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="bulu",
        description="BuLu -- Bridge social media platforms to Cursor agent",
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="Start the BuLu agent service (default)")
    sub.add_parser("setup", help="Interactive configuration wizard")

    args = parser.parse_args()

    if args.command == "setup":
        _run_setup()
    else:
        _run_service()


# ---------------------------------------------------------------------------
# Service (previously main.py)
# ---------------------------------------------------------------------------

def _run_service() -> None:
    import asyncio
    import logging
    import threading

    import uvicorn

    from bulu.config import load_config
    from bulu.executor.task_manager import TaskManager
    from bulu.server import create_app
    from bulu.tui import BuluTUI

    logger = logging.getLogger("bulu-agent")

    async def _main(tui: BuluTUI) -> None:
        config = load_config()
        logger.info("Configuration loaded")

        platforms: list[str] = []
        if config.dingtalk.enabled:
            platforms.append("DingTalk")
        if config.feishu.enabled:
            platforms.append("FeiShu")
        if config.wechat_work.enabled:
            platforms.append("WeChat Work")
        tui.update_header(
            platforms=platforms,
            model=config.cursor.model,
            workspace=config.cursor.workspace,
        )

        task_manager = TaskManager(config.cursor)
        app = create_app()
        need_server = False

        dingtalk_adapter = None
        if config.dingtalk.enabled:
            from bulu.platforms.dingtalk import DingTalkAdapter
            dingtalk_adapter = DingTalkAdapter(config.dingtalk, task_manager)
            logger.info("DingTalk adapter enabled")
        else:
            logger.info("DingTalk adapter disabled")

        feishu_adapter = None
        if config.feishu.enabled:
            from bulu.platforms.feishu import FeiShuAdapter
            feishu_adapter = FeiShuAdapter(config.feishu, task_manager)
            logger.info("FeiShu adapter enabled")
        else:
            logger.info("FeiShu adapter disabled")

        wechat_adapter = None
        if config.wechat_work.enabled:
            from bulu.platforms.wechat_work import WeChatWorkAdapter
            wechat_adapter = WeChatWorkAdapter(config.wechat_work, task_manager)
            app.include_router(wechat_adapter.router)
            need_server = True
            logger.info("WeChat Work adapter enabled (callback at /wechat/callback)")
        else:
            logger.info("WeChat Work adapter disabled")

        if not any([config.dingtalk.enabled, config.feishu.enabled, config.wechat_work.enabled]):
            logger.error("No platform adapters enabled. Enable at least one in config.yaml.")
            sys.exit(1)

        _suppress_sdk_loggers()

        tasks: list[asyncio.Task] = []

        if dingtalk_adapter:
            loop = asyncio.get_running_loop()
            tasks.append(asyncio.create_task(
                loop.run_in_executor(None, lambda: dingtalk_adapter._client_start())
            ))

        if feishu_adapter:
            t = threading.Thread(target=feishu_adapter._client_start, daemon=True)
            t.start()

        if need_server:
            async def _serve() -> None:
                server_config = uvicorn.Config(app, host=config.server.host, port=config.server.port, log_level="info")
                server = uvicorn.Server(server_config)
                await server.serve()
            tasks.append(asyncio.create_task(_serve()))
        elif not tasks:
            logger.info("Running in stream-only mode (no HTTP server)")

        if tasks:
            await asyncio.gather(*tasks)
        elif feishu_adapter:
            try:
                while True:
                    await asyncio.sleep(3600)
            except asyncio.CancelledError:
                pass
        else:
            logger.info("Nothing to run, exiting.")

    def _suppress_sdk_loggers() -> None:
        for name in ("Lark", "lark_oapi", "dingtalk_stream"):
            lg = logging.getLogger(name)
            lg.handlers.clear()
            lg.propagate = True

    tui = BuluTUI()

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()
    root.addHandler(tui.log_handler)

    try:
        with tui.start():
            try:
                asyncio.run(_main(tui))
            except KeyboardInterrupt:
                pass
    except Exception:
        import traceback
        traceback.print_exc()
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
            force=True,
        )
        print("\n[BuLu] TUI failed, falling back to plain mode.\n")
        try:
            asyncio.run(_main(tui))
        except KeyboardInterrupt:
            pass


# ---------------------------------------------------------------------------
# Setup wizard (previously setup.py)
# ---------------------------------------------------------------------------

def _run_setup() -> None:
    import os
    import re
    import shutil
    import subprocess
    from pathlib import Path

    import yaml
    from rich.console import Console
    from rich.panel import Panel
    from rich.prompt import Confirm, Prompt
    from rich.text import Text

    console = Console()

    BANNER = r"""
  ____        _
 | __ ) _   _| |_   _
 |  _ \| | | | | | | |
 | |_) | |_| | | |_| |
 |____/ \__,_|_|\__,_|

  Setup Wizard
"""

    CONFIG_PATH = Path("config.yaml")

    def _find_agent_cli() -> str | None:
        found = shutil.which("agent")
        if found:
            return found
        local = os.path.join(
            os.environ.get("LOCALAPPDATA", ""), "cursor-agent", "agent.cmd"
        )
        if os.path.isfile(local):
            return local
        return None

    def _fetch_models() -> list[tuple[str, str]]:
        agent_bin = _find_agent_cli()
        if not agent_bin:
            return []
        try:
            result = subprocess.run(
                [agent_bin, "models"],
                capture_output=True, text=True, timeout=30,
            )
            raw = result.stdout
            clean = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", raw)
            models = []
            for line in clean.splitlines():
                line = line.strip()
                if " - " in line and not line.lower().startswith(("available", "tip:")):
                    parts = line.split(" - ", 1)
                    model_id = parts[0].strip()
                    display = parts[1].strip() if len(parts) > 1 else model_id
                    if model_id:
                        models.append((model_id, display))
            return models
        except Exception:
            return []

    def _verify_feishu(app_id: str, app_secret: str) -> bool:
        try:
            import lark_oapi as lark
            client = lark.Client.builder().app_id(app_id).app_secret(app_secret).build()
            from lark_oapi.api.auth.v3 import InternalTenantAccessTokenRequest, InternalTenantAccessTokenRequestBody
            req = InternalTenantAccessTokenRequest.builder().request_body(
                InternalTenantAccessTokenRequestBody.builder()
                .app_id(app_id)
                .app_secret(app_secret)
                .build()
            ).build()
            resp = client.auth.v3.tenant_access_token.internal(req)
            return resp.success()
        except Exception:
            return False

    def _verify_dingtalk(client_id: str, client_secret: str) -> bool:
        try:
            import dingtalk_stream
            client = dingtalk_stream.DingTalkStreamClient(
                credential=dingtalk_stream.Credential(client_id, client_secret),
            )
            return client is not None
        except Exception:
            return False

    def step_platforms() -> dict[str, bool]:
        console.print("\n[bold cyan]Step 1/5[/] — Select messaging platforms\n")
        platforms = {}
        platforms["feishu"] = Confirm.ask("  Enable [bold]FeiShu[/] (Lark)?", default=True)
        platforms["dingtalk"] = Confirm.ask("  Enable [bold]DingTalk[/]?", default=False)
        platforms["wechat_work"] = Confirm.ask("  Enable [bold]WeChat Work[/]?", default=False)
        if not any(platforms.values()):
            console.print("[red]  At least one platform must be enabled![/]")
            return step_platforms()
        return platforms

    def step_credentials(platforms: dict[str, bool]) -> dict:
        console.print("\n[bold cyan]Step 2/5[/] — Enter platform credentials\n")
        creds: dict = {}
        if platforms.get("feishu"):
            console.print("  [bold magenta]FeiShu[/]")
            console.print("  Get credentials at: [link=https://open.feishu.cn]open.feishu.cn[/link]")
            creds["feishu"] = {
                "enabled": True,
                "app_id": Prompt.ask("    App ID"),
                "app_secret": Prompt.ask("    App Secret", password=True),
            }
        if platforms.get("dingtalk"):
            console.print("  [bold magenta]DingTalk[/]")
            console.print("  Get credentials at: [link=https://open.dingtalk.com]open.dingtalk.com[/link]")
            creds["dingtalk"] = {
                "enabled": True,
                "client_id": Prompt.ask("    Client ID"),
                "client_secret": Prompt.ask("    Client Secret", password=True),
            }
        if platforms.get("wechat_work"):
            console.print("  [bold magenta]WeChat Work[/]")
            console.print("  Get credentials at: [link=https://work.weixin.qq.com]work.weixin.qq.com[/link]")
            creds["wechat_work"] = {
                "enabled": True,
                "corp_id": Prompt.ask("    Corp ID"),
                "agent_id": int(Prompt.ask("    Agent ID", default="1000002")),
                "secret": Prompt.ask("    Secret", password=True),
                "token": Prompt.ask("    Token"),
                "encoding_aes_key": Prompt.ask("    Encoding AES Key"),
            }
        return creds

    def step_workspace() -> str:
        console.print("\n[bold cyan]Step 3/5[/] — Set workspace path\n")
        console.print("  The workspace is the project directory Cursor agent will work in.")
        default_ws = os.getcwd()
        workspace = Prompt.ask("  Workspace path", default=default_ws)
        ws_path = Path(workspace)
        if not ws_path.exists():
            console.print(f"  [yellow]Warning: {workspace} does not exist yet.[/]")
            if not Confirm.ask("  Continue anyway?", default=True):
                return step_workspace()
        return str(ws_path.resolve())

    def step_model() -> str:
        console.print("\n[bold cyan]Step 4/5[/] — Choose default AI model\n")
        console.print("  Fetching available models...", end="")
        models = _fetch_models()
        if models:
            console.print(f" found [bold]{len(models)}[/] models.\n")
            for i, (mid, name) in enumerate(models, 1):
                current = " [bold yellow](current)[/]" if "current" in name.lower() or "default" in name.lower() else ""
                console.print(f"    {i:>2}. {mid:<35} {name}{current}")
            console.print(f"    {'':>2}  {'auto':<35} Let Cursor choose automatically")
            console.print()
            choice = Prompt.ask("  Enter model name or number", default="auto")
            if choice.isdigit() and 1 <= int(choice) <= len(models):
                return models[int(choice) - 1][0]
            if choice == "auto":
                return ""
            return choice
        else:
            console.print(" [yellow]could not fetch model list.[/]\n")
            console.print("  You can type a model name or press Enter for auto.")
            choice = Prompt.ask("  Model", default="auto")
            return "" if choice == "auto" else choice

    def step_verify(creds: dict) -> None:
        console.print("\n[bold cyan]Step 5/5[/] — Verifying connections\n")
        if "feishu" in creds:
            console.print("  Testing FeiShu...", end=" ")
            ok = _verify_feishu(creds["feishu"]["app_id"], creds["feishu"]["app_secret"])
            console.print("[bold green]OK[/]" if ok else "[bold red]FAILED[/] (check credentials)")
        if "dingtalk" in creds:
            console.print("  Testing DingTalk...", end=" ")
            ok = _verify_dingtalk(creds["dingtalk"]["client_id"], creds["dingtalk"]["client_secret"])
            console.print("[bold green]OK[/]" if ok else "[bold red]FAILED[/] (check credentials)")
        if "wechat_work" in creds:
            console.print("  WeChat Work...", end=" ")
            console.print("[dim]skipped (requires tunnel for full test)[/]")

    def save_config(workspace: str, model: str, creds: dict) -> None:
        console.print()
        config: dict = {
            "cursor": {
                "api_key": "",
                "workspace": workspace,
                "timeout_seconds": 300,
                "model": model,
                "max_session_turns": 20,
                "prompt_prefix": "Be concise. Reply in the same language as the user. Keep responses under 300 words unless the task specifically requires more detail.",
            },
            "dingtalk": creds.get("dingtalk", {"enabled": False, "client_id": "", "client_secret": ""}),
            "feishu": creds.get("feishu", {"enabled": False, "app_id": "", "app_secret": ""}),
            "wechat_work": creds.get("wechat_work", {
                "enabled": False, "corp_id": "", "agent_id": 1000002,
                "secret": "", "token": "", "encoding_aes_key": "",
            }),
            "server": {"host": "0.0.0.0", "port": 8080},
        }
        if CONFIG_PATH.exists():
            if not Confirm.ask(f"  [yellow]{CONFIG_PATH} already exists.[/] Overwrite?", default=False):
                console.print("  [dim]Skipped. Config not modified.[/]")
                return
        CONFIG_PATH.write_text(
            yaml.dump(config, default_flow_style=False, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        console.print(f"  [bold green]Config saved to {CONFIG_PATH}[/]")

    # --- wizard main ---

    console.print(Panel(
        Text(BANNER, style="bold cyan", justify="center"),
        border_style="bright_blue",
        title="[bold bright_blue]BuLu[/]",
        subtitle="[dim]Interactive Configuration[/]",
    ))

    try:
        platforms = step_platforms()
        creds = step_credentials(platforms)
        workspace = step_workspace()
        model = step_model()
        step_verify(creds)
        save_config(workspace, model, creds)

        console.print()
        console.print(Panel(
            "[bold green]Setup complete![/]\n\n"
            "Start the service:\n"
            "  [bold]bulu run[/]\n\n"
            "In chat, send [bold]/help[/] to see available commands.",
            border_style="green",
            title="[bold green]Done[/]",
        ))
    except KeyboardInterrupt:
        console.print("\n[dim]Setup cancelled.[/]")
        sys.exit(0)


if __name__ == "__main__":
    main()
