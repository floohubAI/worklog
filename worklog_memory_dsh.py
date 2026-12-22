"""Run a memory draft through the installed DSH Desktop credential and model route."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from worklog_memory_backend import MODEL_TIMEOUT_SECONDS, _prompt, file_revision, parse_draft
from worklog_projects import read_registry, registry_path
from worklog_store import WorklogError


APP_NAME = "DeepSeek Harness.app"
SANDBOX = "/usr/bin/sandbox-exec"
PROFILE = Path(__file__).with_name("worklog_memory_dsh_profile.json")
LOCAL_TIMEOUT = 8
SYSTEM_PROMPT = "你是 workLog 的记忆整理助手。只处理本轮材料，只返回请求中的 JSON 对象。"
LABEL = re.compile(r"[A-Za-z0-9_.+:/-]{1,160}\Z")
CREDENTIAL_REFERENCE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
CONFIG_ERROR = "无法读取 DSH 的本机模型配置，请核对 Desktop 配置及所选模型。"
TOOL_ERROR = "DSH 后台未满足执行工具隔离要求，本轮未接受草稿。"
ROUTE_FIELDS = ("apiKeyEnv", "api", "baseURL", "displayName", "timeoutMs", "reasoning",
                "defaultContextWindow", "defaultMaxTokens", "defaultInput")
MODEL_FIELDS = ("id", "name", "contextWindow", "maxTokens", "input", "reasoningEfforts", "compat")
REQUIRED_PLUGINS = {"headless-runner", "headless-startup", "agent-loop", "llm", "tool-registry-native"}

# Use the installed Electron carrier's YAML parser. Tagged runtime expressions are data in a dump.
# The settings result contains only model metadata and provider connection fields for this adapter.
YAML_QUERY = r"""
const fs = require("node:fs");
const yaml = require(process.argv[1]);
const schema = yaml.DEFAULT_SCHEMA.extend([
  new yaml.Type("tag:yaml.org,2002:js", {kind: "scalar", construct: () => null}),
]);
const read = path => {
  const stat = path ? fs.statSync(path, {throwIfNoEntry: false}) : null;
  if (path && !stat) return [];
  if (stat && (!stat.isFile() || stat.size > 1024 * 1024)) throw new Error("profile file");
  const rows = yaml.load(fs.readFileSync(path || 0, "utf8"), {schema});
  if (rows == null) return [];
  if (!Array.isArray(rows)) throw new Error("profile rows");
  return rows;
};
const pick = (obj, fields) =>
  Object.fromEntries(fields.filter(key => Object.hasOwn(obj, key)).map(key => [key, obj[key]]));
if (process.argv[2] === "inventory") {
  process.stdout.write(JSON.stringify(read().map(({id, name, disabled, config}) => ({
    id, name, disabled: disabled === true,
    config: ["credentials", "agent-default-model", "llm-pi-ai", "system-prompt", "headless-runner"]
      .includes(id) ? config : undefined,
  }))));
} else {
  const [routeFields, modelFields] = JSON.parse(process.argv[3]);
  const output = [];
  for (const file of process.argv.slice(4)) {
    const rows = read(file);
    for (const row of rows) {
      const {id, disabled, config = {}} = row;
      if (id === "agent-default-model") {
        output.push({id, disabled, config: pick(config, ["provider", "model", "reasoningEffort"])});
      }
      if (id === "llm-pi-ai") {
        const providers = Object.fromEntries(Object.entries(config.providers ?? {}).map(([name, route]) => {
          if (route == null) return [name, null];
          return [name, {
            ...pick(route, routeFields),
            ...(Array.isArray(route.models) ? {models: route.models.map(model => pick(model, modelFields))} : {}),
            ...(route.headers && Object.keys(route.headers).length > 0 ? {unsupportedHeaders: true} : {}),
          }];
        }));
        output.push({id, disabled, providers});
      }
    }
  }
  process.stdout.write(JSON.stringify(output));
}
"""


def _app(home):
    for base in (home / "Applications", Path("/Applications")):
        app = (base / APP_NAME).resolve()
        if os.access(app / "Contents/MacOS/DeepSeek Harness", os.X_OK):
            return app
    return None


def _label(value):
    return isinstance(value, str) and LABEL.fullmatch(value) is not None


def _usable_route(values):
    reference = values.get("apiKeyEnv")
    url = values.get("baseURL")
    if (values.get("api") != "openai-completions" or not isinstance(reference, str)
            or not CREDENTIAL_REFERENCE.fullmatch(reference) or not isinstance(url, str)
            or values.get("unsupportedHeaders")):
        return False
    try:
        parsed = urlsplit(url)
        local = parsed.hostname in ("127.0.0.1", "::1")
        return (parsed.scheme in (("http", "https") if local else ("https",))
                and bool(parsed.hostname) and parsed.username is None and parsed.password is None
                and "?" not in url and "#" not in url)
    except ValueError:
        return False


def _profile_settings(rows):
    selection = {}
    providers = {}
    for row in rows:
        if row["id"] == "agent-default-model":
            selection = {} if row.get("disabled") is True else {**selection, **row["config"]}
        elif row.get("disabled") is True:
            providers.clear()
        else:
            for key, route in row["providers"].items():
                if route is None:
                    providers.pop(key, None)
                else:
                    providers[key] = {**providers.get(key, {}), **route}
    models = {}
    for provider, route in providers.items():
        if not _label(provider) or "/" in provider or not _usable_route(route):
            continue
        for model in route.get("models", ()):
            name = model.get("id")
            if not _label(name):
                continue
            levels = model.get("reasoningEfforts")
            levels = list(filter(_label, levels)) if isinstance(levels, dict) else []
            if model.get("compat", {}).get("supportsReasoningEffort") is False:
                levels = []
            models[f"{provider}/{name}"] = (provider, route, model, levels)
    selected = f"{selection.get('provider')}/{selection.get('model')}"
    default_model = selected if selected in models else None
    default_reasoning = selection.get("reasoningEffort") if default_model else None
    return models, default_model, default_reasoning


def _inventory(rows):
    result = {}
    for row in rows:
        key = row.get("id")
        if not _label(key) or key in result or not isinstance(row.get("name"), str):
            raise WorklogError("memory_backend_config", TOOL_ERROR)
        result[key] = row
    return result


def _patch(rows, allowlist, settings):
    inventory = _inventory(rows)
    return [
        *({"id": key, "disabled": True} for key in inventory if key not in allowlist),
        *({"id": key, "disabled": False, "config": config} for key, config in settings.items()),
    ]


def _check_profile(rows, allowlist, settings):
    active = {key: row for key, row in _inventory(rows).items() if row.get("disabled") is not True}
    if (not (settings.keys() | REQUIRED_PLUGINS) <= active.keys()
            or any(allowlist.get(key) != row["name"] for key, row in active.items())):
        raise WorklogError("memory_backend_config", TOOL_ERROR)
    for key, expected in settings.items():
        config = active[key].get("config") or {}
        if any(config.get(field) != value for field, value in expected.items()):
            raise WorklogError("memory_backend_config", TOOL_ERROR)
    selection = settings.get("agent-default-model")
    if selection is not None and active["agent-default-model"]["config"].get("reasoningEffort") != selection.get("reasoningEffort"):
        raise WorklogError("memory_backend_config", CONFIG_ERROR)
    return sorted(active)


def _policy(root, original_home, credentials, app, executable, projects):
    def subpath(path):
        return f"(subpath {json.dumps(str(Path(path).resolve()), ensure_ascii=False)})"

    def literal(path):
        return f"(literal {json.dumps(str(path), ensure_ascii=False)})"

    restricted = " ".join(sorted({subpath(path) for path in
                                  ("/Users", "/Volumes", "/private/tmp", "/private/var/folders",
                                   original_home, *projects)}))
    return (
        "(version 1)(allow default)"
        f"(deny file-read-data (require-all (require-any {restricted}) "
        f"(require-not (require-any {subpath(root)} {subpath(app)} {literal(credentials)}))))"
        f'(deny file-write* (require-not (require-any {subpath(root)} (literal "/dev/null"))))'
        f"(deny process-exec (require-not {literal(executable)}))"
    )


def _final_text(stdout, stderr, status):
    events = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        try:
            value = json.loads(line)
            if not isinstance(value, dict) or value.get("type") not in (
                "session", "status", "thinking", "text", "final", "error", "tool_call", "tool_result"
            ):
                raise ValueError("event")
        except (UnicodeError, ValueError, RecursionError) as error:
            raise WorklogError("invalid_memory_backend_event", "DSH 返回了无法识别的后台事件。") from error
        events.append(value)

    if any(event["type"] in ("tool_call", "tool_result") for event in events):
        raise WorklogError("invalid_memory_backend_event", TOOL_ERROR)
    finals = [event for event in events if event["type"] == "final"]
    reason = finals[0].get("reason") if len(finals) == 1 else None
    if status or any(event["type"] == "error" for event in events) or (
            isinstance(reason, dict) and reason.get("kind") != "completed"):
        details = reason.get("error") if isinstance(reason, dict) else None
        details = details if isinstance(details, dict) else {}
        diagnostic = (stdout + stderr).lower()
        if (details.get("code") in ("AUTH", "MISSING_CREDENTIAL", "INVALID_CREDENTIAL")
                or details.get("status") in (401, 403) or any(marker in diagnostic for marker in (
            b"missing_credential", b"invalid_credential", b"no credential", b"no api key",
            b"401 unauthorized", b"403 forbidden", b"authentication_error", b"invalid api key"
        ))):
            raise WorklogError("memory_auth_failed", "DSH 无法通过认证，请修复原 DSH 模型登录。")
        if b"sandbox_apply" in diagnostic or b"sandbox-exec:" in diagnostic:
            raise WorklogError("memory_backend_unavailable", "DSH 无法启用 macOS 后台隔离。")
        if b"context_length_exceeded" in diagnostic or b"context window" in diagnostic:
            raise WorklogError("memory_context_too_large", "本轮材料超过 DSH 模型的上下文容量。")
        raise WorklogError("memory_backend_failed", "DSH 后台整理失败，请核对模型及原 DSH 配置。")
    if not isinstance(reason, dict) or not isinstance(finals[0].get("text"), str):
        raise WorklogError("invalid_memory_backend_event", "DSH 没有返回唯一且成功的结束事件。")
    return finals[0]["text"]


class DshExecution:
    def __init__(self, command, cwd, env, prompt_file, credential, evidence, executable_revision):
        self.command = command
        self.cwd = cwd
        self.env = env
        self.prompt_file = prompt_file
        self.credential = credential
        self.evidence = evidence
        self.executable_revision = executable_revision
        self.credential_revision = file_revision(credential)

    def start(self):
        paths, revision = self.executable_revision
        if file_revision(*paths) != revision:
            raise WorklogError("memory_backend_config", "DSH 在准备期间已更新，请重新整理。")
        with self.prompt_file.open("rb") as prompt:
            return subprocess.Popen(self.command, cwd=self.cwd, env=self.env, stdin=prompt,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)

    def finish(self, child, *, submit):
        try:
            stdout, stderr = child.communicate(timeout=MODEL_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired as error:
            child.kill()
            child.communicate()
            raise WorklogError("memory_backend_timeout", "DSH 整理超时，已保留原结果和处理进度。") from error
        draft = parse_draft(_final_text(stdout, stderr, child.returncode))
        self.evidence.update(tool_events=0, credential_metadata_unchanged=file_revision(self.credential) == self.credential_revision)
        return draft


class DshMemoryAdapter:
    def __init__(self, home=None):
        self.home = (Path.home() if home is None else Path(home)).resolve()
        self.dsh_home = Path(os.environ.get("DSH_HOME", self.home / ".dsh")).expanduser().resolve()
        self.config_path = self.dsh_home / "profiles" / "desktop" / "cordis.patch.yml"
        self.home_config = self.dsh_home / "cordis.patch.yml"
        self.credential = self.dsh_home / ".credentials.yaml"
        self.app = _app(self.home)
        self.model = self.reasoning = None
        self._settings = None
        self._selected = None
        if self.app:
            self.executable = self.app / "Contents/MacOS/DeepSeek Harness"
            self.archive = self.app / "Contents/Resources/app.asar"
            modules = self.archive / "dsh/node_modules"
            self.yaml = modules / "js-yaml"
            self.cli = modules / "@deepseek-ai/dsh-desktop-host/lib/cli.js"

    def _local_command(self, arguments, *, environment, cwd, input_data=None):
        try:
            result = subprocess.run([str(self.executable), "--expose-internals", *map(str, arguments)],
                                    cwd=cwd, env=environment, input=input_data, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, timeout=LOCAL_TIMEOUT, check=True)
            return result.stdout
        except (OSError, subprocess.SubprocessError) as error:
            raise WorklogError("memory_backend_config", CONFIG_ERROR) from error

    def _yaml_query(self, mode, *arguments, environment, cwd, input_data=None):
        output = self._local_command(["-e", YAML_QUERY, self.yaml, mode, *arguments],
                                     environment=environment, cwd=cwd, input_data=input_data)
        try:
            return json.loads(output)
        except (ValueError, RecursionError) as error:
            raise WorklogError("memory_backend_config", CONFIG_ERROR) from error

    @staticmethod
    def _environment(home):
        return {"HOME": str(home), "CFFIXED_USER_HOME": str(home), "DSH_HOME": str(home / ".dsh"),
                "TMPDIR": str(home), "PATH": "/usr/bin:/bin", "ELECTRON_RUN_AS_NODE": "1",
                "DSH_TELEMETRY_DISABLED": "1"}

    def _load_settings(self):
        if self._settings is None:
            if self.app is None:
                self._settings = ({}, None, None)
            else:
                rows = self._yaml_query("settings", json.dumps([ROUTE_FIELDS, MODEL_FIELDS]),
                                        self.config_path, self.home_config,
                                        environment=self._environment(self.home), cwd=self.home)
                try:
                    self._settings = _profile_settings(rows)
                except (AttributeError, KeyError, TypeError, ValueError) as error:
                    raise WorklogError("memory_backend_config", CONFIG_ERROR) from error
        return self._settings

    def options(self):
        models, model, reasoning = self._load_settings()
        return {"models": [{"id": key, "reasoning": value[3]} for key, value in models.items()],
                "default_model": model, "default_reasoning": reasoning}

    def problem(self):
        if sys.platform != "darwin" or not Path(SANDBOX).is_file():
            return "当前环境缺少 DSH 后台所需的 macOS 隔离。"
        if self.app is None:
            return "未找到 DeepSeek Harness 桌面应用，请安装并登录。"
        if not self.credential.is_file():
            return "未找到 DSH 原生凭据文件，请在原应用完成模型登录。"
        try:
            models, _, _ = self._load_settings()
        except WorklogError as error:
            return str(error)
        if not models:
            return "未找到兼容的 DSH 本机模型，请在 Desktop 配置带原生凭据引用的模型服务。"
        return None

    def credential_revision(self):
        return file_revision(self.credential, self.config_path, self.home_config)

    def select(self, model, reasoning):
        models, default_model, default_reasoning = self._load_settings()
        self.model = model if model is not None else default_model
        self.reasoning = reasoning
        if self.model not in models:
            raise WorklogError("memory_backend_config", "DSH 的已选模型或默认模型未配置可用路线。")
        self._selected = models[self.model]
        if reasoning is None and self.model == default_model:
            self.reasoning = default_reasoning
        if self.reasoning is not None and self.reasoning not in self._selected[3]:
            raise WorklogError("memory_backend_config", "DSH 的已选模型不支持此推理强度。")
        return self

    @contextmanager
    def prepare(self, plan, *, run):
        if problem := self.problem():
            raise WorklogError("memory_backend_unavailable", problem)
        if self._selected is None:
            self.select(None, None)
        credential = self.credential.resolve(strict=True)
        provider, route, model, _ = self._selected
        selection = {"provider": provider, "model": model["id"]}
        if self.reasoning is not None:
            selection["reasoningEffort"] = self.reasoning
        route = {key: route[key] for key in ROUTE_FIELDS if key in route}
        route.update(models=[model], retryPolicy={"mode": "normal", "maxRetries": 0})
        settings = {
            "system-prompt": {"includeRuntimeContext": False, "personaPrefix": SYSTEM_PROMPT},
            "agent-default-model": selection,
            "credentials": {"path": str(credential), "watch": False},
            "llm-pi-ai": {"providers": {provider: route}},
        }
        with TemporaryDirectory(prefix="worklog-memory-dsh-") as temporary:
            root = Path(temporary).resolve()
            cwd = root / "empty"
            cwd.mkdir(mode=0o700)
            env = self._environment(root)
            archive_paths = (self.executable, self.archive)
            archive_revision = file_revision(*archive_paths)
            arguments = [self.cli, "--profile", "headless"]
            base = self._local_command([*arguments, "--dump-default-config"], environment=env, cwd=cwd)
            rows = self._yaml_query("inventory", environment=env, cwd=cwd, input_data=base)
            allowlist = json.loads(PROFILE.read_text(encoding="utf-8"))
            patch_path = root / "controlled-profile.yml"
            patch_path.write_text(json.dumps(_patch(rows, allowlist, settings)), encoding="utf-8")
            arguments.extend(("--patch", str(patch_path)))
            composed = self._local_command([*arguments, "--dump-config"], environment=env, cwd=cwd)
            rows = self._yaml_query("inventory", environment=env, cwd=cwd, input_data=composed)
            active_plugins = _check_profile(rows, allowlist, settings)
            projects = {} if run == "synthetic" else read_registry(registry_path(self.home))
            if path := plan.get("project", {}).get("path"):
                projects[path] = {}
            policy = _policy(root, self.home, credential, self.app, self.executable, projects)
            material = root / "input.txt"
            material.write_text(_prompt(plan), encoding="utf-8")
            command = [SANDBOX, "-p", policy, str(self.executable), "--expose-internals",
                       *map(str, arguments), "--json", "-"]
            evidence = {"loaded_plugins": active_plugins, "credential_source": "dsh_native_store"}
            yield DshExecution(command, cwd, env, material, credential, evidence, (archive_paths, archive_revision))
