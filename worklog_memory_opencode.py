"""Generate memory through an authenticated, one-shot OpenCode service."""

import base64
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import secrets
import select
import subprocess
from tempfile import TemporaryDirectory
import time
from urllib.parse import urlsplit

from worklog_host_config import config_paths, parse_opencode_config
from worklog_memory_backend import MODEL_TIMEOUT_SECONDS, _prompt, file_revision, parse_draft
from worklog_store import WorklogError

GENERATE_TEXT = "/api/experimental/generate/text"
STARTUP_SECONDS = 20
MODEL_READY_SECONDS = 25
LOCAL_IO_SECONDS = 3
RETRY_DELAYS = (1, 3)
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
FILE_REFERENCE = re.compile(r"\{file:([^{}]+)\}")


def _executable(home):
    candidates = (
        home / ".local/bin/opencode",
        home / ".opencode/bin/opencode",
        Path("/opt/homebrew/bin/opencode"),
        Path("/usr/local/bin/opencode"),
        Path("/Applications/OpenCode.app/Contents/Resources/opencode-cli"),
    )
    return next((path for path in candidates if path.is_file() and os.access(path, os.X_OK)), None)


def _merge_config(base, override):
    # Native object settings can be layered across both forms of the config and a custom override.
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge_config(base[key], value)
        else:
            base[key] = value


def _auth_file(reference, config_dir, home):
    if reference.startswith("~/"):
        return home / reference[2:]
    return config_dir / reference


def _model_name(value):
    if not isinstance(value, str) or "{" in value or any(char.isspace() for char in value):
        return None
    # Root OpenCode model configuration does not retain a variant suffix.
    name = value.partition("#")[0]
    provider, _, model = name.partition("/")
    return name if provider and model else None


def _listen_port(stdout):
    deadline = time.monotonic() + STARTUP_SECONDS
    output = b""
    try:
        while b"\n" not in output and len(output) < 8192:
            ready, _, _ = select.select([stdout], [], [], max(0, deadline - time.monotonic()))
            if not ready:
                break
            chunk = os.read(stdout.fileno(), 8192 - len(output))
            if not chunk:
                break
            output += chunk
        if b"\n" not in output:
            raise ValueError("missing ready record")
        url = urlsplit(json.loads(output.splitlines()[0])["url"])
        if (url.scheme, url.hostname) != ("http", "127.0.0.1") or (
            url.path not in ("", "/") or not url.port or url.username or url.password or url.query or url.fragment
        ):
            raise ValueError("private listen address")
        return url.port
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        raise WorklogError(
            "memory_backend_unavailable",
            "OpenCode 私有服务未就绪，请核对原 CLI 是否支持无会话生成（OpenCode 2.4.3 已验证）。",
        ) from error


def _stop_service(process):
    process.stdin.close()
    try:
        process.wait(timeout=3)
        return "stdin_closed" if process.returncode == 0 else "exited"
    except subprocess.TimeoutExpired:
        process.terminate()
        try:
            process.wait(timeout=2)
            return "terminated"
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)
            return "killed"


class OpenCodeService:
    def __init__(self, port, password):
        self.port = port
        token = base64.b64encode(f"opencode:{password}".encode()).decode("ascii")
        self.headers = {"Authorization": f"Basic {token}", "Content-Type": "application/json"}

    def send(self, method, route, body=None):
        # Direct loopback HTTP avoids proxies and redirects. Request bytes are written here
        # so a lease check covers submission, with response waiting left to the caller.
        connection = HTTPConnection("127.0.0.1", self.port, timeout=LOCAL_IO_SECONDS)
        try:
            connection.request(method, route, body=body, headers=self.headers)
            return connection
        except (OSError, HTTPException):
            connection.close()
            raise

    def receive(self, connection, deadline):
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            connection.sock.settimeout(remaining)
            response = connection.getresponse()
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError("response size")
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError("response object")
            return response.status, body
        finally:
            connection.close()

    def wait_for_model(self, model, deadline):
        route = "/api/model" if model else "/api/model/default"
        while time.monotonic() < deadline:
            try:
                status, body = self.receive(
                    self.send("GET", route), min(deadline, time.monotonic() + LOCAL_IO_SECONDS)
                )
                if status == 200:
                    data = body.get("data")
                    rows = data if model else [data]
                    if isinstance(rows, list):
                        for row in rows:
                            if not isinstance(row, dict):
                                continue
                            provider, model_id = row.get("providerID"), row.get("id")
                            if not isinstance(provider, str) or not isinstance(model_id, str):
                                continue
                            name = _model_name(f"{provider}/{model_id}")
                            if name and (model is None or name == model):
                                return name
                if status in (401, 403, 404):
                    break
            except (OSError, HTTPException, ValueError, RecursionError):
                pass
            time.sleep(0.25)
        raise WorklogError(
            "memory_backend_unavailable",
            "OpenCode 未识别到所选模型，请核对原 CLI 中的模型配置和服务登录。",
        )


class OpenCodeExecution:
    def __init__(self, service, prompt, model, reasoning, pid):
        self.service = service
        provider, _, model_id = model.partition("/")
        self.model = {"providerID": provider, "id": model_id}
        if reasoning is not None:
            self.model["variant"] = reasoning
        self.payload = json.dumps({"prompt": prompt, "model": self.model}, ensure_ascii=False).encode("utf-8")
        self.deadline = time.monotonic() + MODEL_TIMEOUT_SECONDS
        self.evidence = {
            "tool_boundary": "stateless_generate_text",
            "private_service_pid": pid,
            "model": model,
            "reasoning": reasoning,
            "cold_start_retries": 0,
        }

    def start(self):
        try:
            return self.service.send("POST", GENERATE_TEXT, self.payload)
        except (OSError, HTTPException) as error:
            raise WorklogError("memory_backend_failed", "无法向 OpenCode 私有服务提交整理材料。") from error

    def finish(self, child, *, submit):
        for delay in (*RETRY_DELAYS, None):
            try:
                status, body = self.service.receive(child, self.deadline)
            except TimeoutError as error:
                raise WorklogError("memory_backend_timeout", "OpenCode 整理超时，已保留处理进度。") from error
            except (OSError, HTTPException, ValueError, RecursionError) as error:
                raise WorklogError("invalid_memory_backend_event", "OpenCode 私有服务返回了无法读取的结果。") from error
            if status == 200:
                value = body.get("data")
                text = value.get("text") if isinstance(value, dict) else None
                return parse_draft(text)
            tag = body.get("_tag")
            if status == 502 and tag == "ProviderRequestError" and body.get("reason") == "authentication":
                raise WorklogError("memory_auth_failed", "OpenCode 的模型服务认证失败，请在原 CLI 修复登录。")
            # A matching local resolution failure happens before OpenCode calls the provider.
            # Provider errors and arbitrary HTTP failures never resend material.
            if not (status == 404 and tag == "ModelNotFoundError"
                    and body.get("providerID") == self.model["providerID"]
                    and body.get("modelID") == self.model["id"]):
                break
            if delay is None or time.monotonic() + delay >= self.deadline:
                raise WorklogError("memory_backend_unavailable", "OpenCode 无法解析所选模型，请核对原 CLI 的模型配置。")
            time.sleep(delay)
            child = submit(self.start)
            self.evidence["cold_start_retries"] += 1
        raise WorklogError("memory_backend_failed", "OpenCode 整理失败，请核对所选模型和原 CLI 后重试。")


class OpenCodeMemoryAdapter:
    def __init__(self, home=None):
        self.home = (Path.home() if home is None else Path(home)).resolve()
        self.executable = _executable(self.home)
        self.environ = {**os.environ, "HOME": str(self.home)}
        for key in ("OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR"):
            if value := self.environ.get(key):
                self.environ[key] = str(Path(value).expanduser().absolute())
        paths = config_paths("opencode", self.home, environ=self.environ)
        if root := self.environ.get("OPENCODE_CONFIG_DIR"):
            paths[-2:] = [Path(root) / path.name for path in paths[-2:]]
        # Match the CLI's user configuration priority, with OPENCODE_CONFIG taking precedence.
        paths[-2:] = reversed(paths[-2:])
        self.config_paths = [path.expanduser().absolute() for path in paths]
        self.config_path = next((path for path in self.config_paths if path.is_file()), self.config_paths[0])
        self.model = self.reasoning = None
        self.config_revision = None

    def _config(self):
        values = {}
        references = []
        try:
            for path in reversed(self.config_paths):
                try:
                    text = path.read_text(encoding="utf-8")
                except FileNotFoundError:
                    continue
                _merge_config(values, parse_opencode_config(text))
                references.extend(_auth_file(ref, path.parent, self.home) for ref in FILE_REFERENCE.findall(text))
            if content := self.environ.get("OPENCODE_CONFIG_CONTENT"):
                _merge_config(values, parse_opencode_config(content))
            return values, references
        except (OSError, ValueError, RecursionError) as error:
            raise WorklogError("memory_backend_config", "无法读取 OpenCode 本机的 JSON 或 JSONC 配置。") from error

    def problem(self):
        if self.executable is None:
            return "未找到 OpenCode CLI，请安装并登录 OpenCode。"
        return None

    def options(self):
        config, _ = self._config()
        models = {}
        unavailable = set()
        for key in ("provider", "providers"):
            providers = config.get(key, {})
            if not isinstance(providers, dict):
                raise WorklogError("memory_backend_config", "OpenCode 的模型服务配置无效。")
            for provider, definition in providers.items():
                if not isinstance(definition, dict):
                    continue
                definitions = definition.get("models", {})
                if not isinstance(definitions, dict):
                    raise WorklogError("memory_backend_config", "OpenCode 的模型列表无效。")
                for model, spec in definitions.items():
                    model_name = _model_name(f"{provider}/{model}")
                    if not model_name or not isinstance(spec, dict):
                        continue
                    if spec.get("disabled") or spec.get("type", "chat") != "chat":
                        unavailable.add(model_name)
                        models.pop(model_name, None)
                        continue
                    variants = spec.get("variants", [])
                    if isinstance(variants, list):
                        variants = [row.get("id") for row in variants if isinstance(row, dict)]
                    if not isinstance(variants, (dict, list)):
                        variants = []
                    models[model_name] = sorted({
                        variant for variant in variants if isinstance(variant, str) and variant
                    })
        default = _model_name(config.get("model"))
        if default and default not in unavailable:
            models.setdefault(default, [])
        return {
            "models": [{"id": model, "reasoning": models[model]} for model in sorted(models)],
            "default_model": default,
            "default_reasoning": None,
        }

    def credential_revision(self):
        # OpenCode owns credential reads and refreshes. Track only metadata for changes
        # to its native stores and explicitly referenced credential files.
        try:
            _, references = self._config()
        except WorklogError:
            references = []
        data_home = Path(self.environ.get("XDG_DATA_HOME", self.home / ".local/share")) / "opencode"
        native_db = data_home / self.environ.get("OPENCODE_DB", "opencode.db")
        return file_revision(
            *self.config_paths, data_home / "auth.json", native_db,
            native_db.with_name(f"{native_db.name}-wal"), *dict.fromkeys(references),
        )

    def select(self, model, reasoning):
        self.config_revision = file_revision(*self.config_paths)
        options = self.options()
        self.model = model or options["default_model"]
        self.reasoning = reasoning

    @contextmanager
    def prepare(self, plan, *, run):
        if problem := self.problem():
            raise WorklogError("memory_backend_unavailable", problem)
        if self.config_revision is None:
            self.select(None, None)
        if self.config_revision != file_revision(*self.config_paths):
            raise WorklogError("memory_backend_config", "OpenCode 本机配置在本轮开始后发生变化，请重新整理。")
        password = secrets.token_urlsafe(32)
        env = {
            **self.environ,
            "OPENCODE_PASSWORD": password,
            "OPENCODE_CONFIG_PROJECT_DISABLE": "1",
            "OPENCODE_DISABLE_CLAUDE_CODE": "1",
            "OPENCODE_FILEWATCHER_DISABLE": "1",
            "OPENCODE_DISABLE_FFF": "1",
        }
        for key in ("OPENCODE_SERVER_PASSWORD", "OPENCODE_PTY_HANDOFF", "OPENCODE_SIMULATE"):
            env.pop(key, None)
        command = [str(self.executable), "serve", "--stdio", "--port", "0", "--hostname", "127.0.0.1"]
        with TemporaryDirectory(prefix="worklog-memory-opencode-") as root:
            with subprocess.Popen(
                command, cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, start_new_session=True,
            ) as process:
                execution = None
                try:
                    service = OpenCodeService(_listen_port(process.stdout), password)
                    self.model = service.wait_for_model(self.model, time.monotonic() + MODEL_READY_SECONDS)
                    if self.config_revision != file_revision(*self.config_paths):
                        raise WorklogError("memory_backend_config", "OpenCode 本机配置在准备期间发生变化，请重新整理。")
                    prompt = _prompt(plan) + "\n只返回 JSON 对象，不使用 Markdown 代码块，也不要添加其他字段。"
                    execution = OpenCodeExecution(service, prompt, self.model, self.reasoning, process.pid)
                    yield execution
                finally:
                    exited = _stop_service(process)
                    if execution is not None:
                        execution.evidence["private_service_exit"] = exited
