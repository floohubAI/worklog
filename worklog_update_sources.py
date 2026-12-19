"""Inventory workLog installations and check their own update channels without installing."""

from functools import lru_cache
from hashlib import sha256
from http.client import HTTPException
from io import BytesIO
import json
from lzma import LZMAError
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import stat
import subprocess
from tarfile import TarError, open as open_tar
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from worklog_release import (
    REPOSITORY, RELEASES_PAGE, VERSION_NUMBER, github_releases, parse_version, product_asset, product_version,
)
from worklog_schedule import (
    CODEX_DESKTOP, CODEX_PLUGIN, DSH_PACKAGE, JSON_COMMENTS, JSON_TRAILING_COMMA,
    OPENCODE_PACKAGE, config_paths as host_config_paths, opencode_selector, opencode_worklog,
)

GITHUB = f"https://github.com/{REPOSITORY}.git"
NPM = "https://registry.npmjs.org"
CODEX_BRANCH = "codex-marketplace"
CODEX_CATALOG = ".agents/plugins/marketplace.json"
CODEX_MANIFEST = "worklog-panel/.codex-plugin/plugin.json"
GIT_FETCH_TIMEOUT = 20
GIT_FETCH_ATTEMPTS = 2
OPENCODE_MANIFEST = "gui/opencode/package.json"
DSH_CLI = "/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"
OPENCODE_CLI = "/Applications/OpenCode.app/Contents/Resources/opencode-cli"
REVISION = re.compile(r"[a-f0-9]{40}")
LEGACY_CODEX_ROOT = re.compile(r"(gui-codex-v[0-9.]+)-([a-f0-9]{16})-[a-f0-9]{8}")
SOURCE_ERRORS = (OSError, HTTPException, ValueError, TypeError, KeyError, RecursionError, subprocess.SubprocessError)
QUERY_ERRORS = (*SOURCE_ERRORS, BadZipFile, EOFError, LZMAError, RuntimeError, ZlibError)


class GitFetchError(ValueError):
    pass


def _object(value):
    return value if isinstance(value, dict) else {}


def _metadata(path, *, jsonc=False):
    try:
        text = path.read_text(encoding="utf-8")
        if jsonc:
            text = JSON_COMMENTS.sub(lambda match: match[1] or "", text)
            text = JSON_TRAILING_COMMA.sub(lambda match: match[1] or "", text)
        return _object(json.loads(text))
    except (OSError, ValueError, RecursionError):
        return {}


def _stable_version(version, component="cli"):
    if component in ("cli", "codex", "product"):
        return parse_version(version, component)
    return parse_version(f"v{version}") if isinstance(version, str) else None


def _native(command, cwd, env):
    return subprocess.run(command, cwd=cwd, env=env, text=True, capture_output=True,
                          timeout=8, check=True).stdout


def _codex_inventory(home, config, environ):
    cli = shutil.which("codex", path=environ.get("PATH", os.defpath)) or next(
        (path for path in CODEX_DESKTOP if os.access(path, os.X_OK)), None
    )
    if not cli or config.name != "config.toml":
        return None
    output = _native([cli, "plugin", "list", "--json"], config.parent,
                     {**environ, "HOME": str(home), "CODEX_HOME": str(config.parent)})
    return _object(json.loads(output)).get("installed")


def _dsh_inventory(home, config, environ, lock, selector, version):
    cli = DSH_CLI if os.access(DSH_CLI, os.X_OK) else shutil.which(
        "dsh", path=environ.get("PATH", os.defpath)
    )
    if not cli:
        return {}
    text = lock.read_text(encoding="utf-8")
    importer = re.search(r"(?m)^  \.[ \t]*:[ \t]*\n((?:^    .*\n|^\n)+)", text)
    dependencies = re.search(r"(?m)^    dependencies:[ \t]*\n((?:^      .*\n|^\n)+)",
                             importer[1]) if importer else None
    specifier = re.search(r"""(?m)^      ['"]?worklog-dsh['"]?:[ \t]*\n        specifier:[ \t]*([^\r\n]+)""",
                          dependencies[1]) if dependencies else None
    if not specifier or specifier[1].strip().strip("'\"") != selector:
        return {}
    registries = [value for key, value in environ.items() if key.lower() == "npm_config_registry"]
    for npmrc in (home / ".npmrc", config.parent / ".npmrc"):
        if npmrc.is_file():
            registries.extend(re.findall(r"(?m)^\s*registry\s*=\s*(\S+)", npmrc.read_text(encoding="utf-8")))
    # DSH locks the profile even for `list`. Let it read the recorded resolution
    # using an isolated copy so discovery never acquires the live profile's lock.
    with TemporaryDirectory(prefix="worklog-dsh-inventory-") as directory:
        root = Path(directory)
        profile = root / "profiles/desktop"
        package = profile / f"node_modules/{DSH_PACKAGE}"
        package.mkdir(parents=True)
        shutil.copyfile(config, profile / "package.json")
        (profile / "pnpm-lock.yaml").write_text(text, encoding="utf-8")
        shutil.copyfile(config.parent / f"node_modules/{DSH_PACKAGE}/package.json", package / "package.json")
        env = {key: value for key, value in environ.items() if not key.lower().startswith(("npm_config_", "pnpm_"))}
        output = _native([cli, "plugin", "--profile", "desktop", "list", "--json"], root,
                         {**env, "HOME": str(root), "DSH_HOME": str(root)})
        for row in json.loads(output):
            if _object(row).get("path") == str(profile.resolve()):
                package = _object(_object(row.get("dependencies")).get(DSH_PACKAGE))
                public_tarball = _npm_tarball(version)
                if (package.get("resolved") == public_tarball and any(url.rstrip("/") != NPM for url in registries)
                        and f"tarball: {public_tarball}" not in text):
                    return {}
                return package
    return {}


def _opencode_inventory(home, config, environ):
    cli = OPENCODE_CLI if os.access(OPENCODE_CLI, os.X_OK) else shutil.which(
        "opencode", path=environ.get("PATH", os.defpath)
    )
    if cli:
        return _native([cli, "plugin", "list"], config.parent,
                       {**environ, "HOME": str(home), "OPENCODE_CONFIG": str(config)})
    return ""


def _market_ref_fallback(text):
    """Read the native single-line Marketplace ref when tomllib is unavailable."""
    in_market = False
    for line in text.splitlines():
        if line.lstrip().startswith("["):
            in_market = bool(re.fullmatch(
                r"""\s*\[\s*marketplaces\s*\.\s*(?:worklog-codex|"worklog-codex"|'worklog-codex')\s*\]\s*(?:\#.*)?""",
                line,
            ))
        elif in_market:
            match = re.fullmatch(r"""\s*ref\s*=\s*("(?:[^"\\]|\\.)*"|'[^']*')\s*(?:\#.*)?""", line)
            if match:
                value = match[1]
                return json.loads(value) if value.startswith('"') else value[1:-1]
    return None


def _market_ref(config):
    try:
        text = config.read_text(encoding="utf-8")
        try:
            import tomllib
        except ImportError:
            return _market_ref_fallback(text)
        return _object(_object(tomllib.loads(text).get("marketplaces")).get("worklog-codex")).get("ref")
    except (OSError, ValueError, RecursionError):
        return None


def _official_repo(source):
    if not isinstance(source, str):
        return False
    return source.lower().removesuffix(".git") in {
        f"github:{REPOSITORY.lower()}", REPOSITORY.lower(),
        f"https://github.com/{REPOSITORY.lower()}", f"git+https://github.com/{REPOSITORY.lower()}",
        f"git+ssh://git@github.com/{REPOSITORY.lower()}", f"ssh://git@github.com/{REPOSITORY.lower()}",
        f"git@github.com:{REPOSITORY.lower()}",
    }


def _git_channel(source, ref, branch):
    if ref in (branch, f"refs/heads/{branch}"):
        return {"kind": "git", "source": source, "ref": branch}
    if isinstance(ref, str):
        tag = ref.removeprefix("refs/tags/")
        if re.fullmatch(r"[a-fA-F0-9]{7,40}", ref):
            return {"kind": "fixed", "source": source, "ref": ref.lower()}
        if re.fullmatch(r"(?:gui-(?:codex|opencode)-)?v?" + VERSION_NUMBER + r"(?:-[0-9A-Za-z.-]+)?", tag):
            return {"kind": "fixed", "source": source, "ref": tag}
        if re.fullmatch(r"refs/tags/[A-Za-z0-9][A-Za-z0-9._/-]*", ref):
            return {"kind": "fixed", "source": source, "ref": ref}
    return {"kind": "unknown"}


def _release_asset_url(tag, name):
    return f"{RELEASES_PAGE}/download/{tag}/{name}"


def _dsh_tarball(version):
    return f"{DSH_PACKAGE}-{version}.tgz"


def _npm_tarball(version):
    return f"{NPM}/{DSH_PACKAGE}/-/{_dsh_tarball(version)}"


def _local_path(selector, config):
    if not isinstance(selector, str):
        return None
    try:
        if selector.startswith("file://"):
            url = urlsplit(selector)
            if url.netloc not in ("", "localhost") or url.query or url.fragment:
                return None
            selector = unquote(url.path)
        elif selector.startswith("file:"):
            selector = unquote(selector[5:])
        elif "://" in selector or selector.startswith(("git+", "github:")):
            return None
        return (config.parent / selector).resolve()
    except (OSError, ValueError, RuntimeError):
        return None


def _installation(component, anchor, version, channel, evidence, *, revision=None, content=None):
    key = sha256(os.fsencode(str(anchor))).hexdigest()
    identity = f"{component}:{key}"
    fingerprint = sha256(json.dumps([identity, version, revision, channel, content],
                                    sort_keys=True).encode()).hexdigest()
    return {"component": component, "installation_id": identity, "fingerprint": fingerprint,
            "installed_version": version, "installed_revision": revision,
            "channel": channel, "evidence": evidence}


def _codex_cache_root(config, plugin_id):
    market = plugin_id.partition("@")[2]
    return config.parent / f"plugins/cache/{market}/worklog-codex"


def _codex_cached(config, plugin_id):
    for path in sorted(_codex_cache_root(config, plugin_id).glob("*")):
        manifest = _metadata(path / ".codex-plugin/plugin.json")
        installed = manifest.get("version")
        if (manifest.get("name") == "worklog-codex" and isinstance(installed, str)
                and parse_version(f"gui-codex-v{installed}", "codex") and path.name in (installed, "local")):
            yield path.resolve(), installed


def _codex_fallback(config):
    try:
        text = config.read_text(encoding="utf-8")
        try:
            import tomllib
        except ImportError:
            ids = re.findall(r"""(?m)^\s*\[\s*plugins\s*\.\s*["']([^"']+)["']\s*\]""", text)
        else:
            ids = _object(tomllib.loads(text).get("plugins"))
    except SOURCE_ERRORS:
        return
    for plugin_id in ids:
        if not CODEX_PLUGIN.fullmatch(plugin_id):
            continue
        cached = list(_codex_cached(config, plugin_id))
        if not cached:
            continue
        versions = {version for _, version in cached}
        evidence = {"config_paths": [str(config)], "plugin_id": plugin_id,
                    "cache_paths": [str(path) for path, _ in cached]}
        version = f"gui-codex-v{next(iter(versions))}" if len(versions) == 1 else None
        yield _installation("codex", config.parent.resolve() / plugin_id, version, {"kind": "unknown"}, evidence)


def _codex_installations(home, configs, environ, inventory):
    for config in configs:
        if not config.is_file():
            continue
        try:
            installed = inventory(config) if inventory is not None else _codex_inventory(home, config, environ)
        except SOURCE_ERRORS:
            installed = None
        if not isinstance(installed, list):
            yield from _codex_fallback(config)
            continue
        for entry in installed:
            entry = _object(entry)
            plugin_id = entry.get("pluginId")
            if not isinstance(plugin_id, str) or not CODEX_PLUGIN.fullmatch(plugin_id) or entry.get("installed") is False:
                continue
            version = f"gui-codex-v{entry.get('version')}"
            if not _stable_version(version, "codex"):
                version = None
            source = _object(entry.get("marketplaceSource"))
            path = _object(entry.get("source")).get("path")
            installed_path = _local_path(path, config) if isinstance(path, str) and path else None
            channel = {"kind": "unknown"}
            if installed_path and plugin_id == "worklog-codex@worklog-codex" and source.get("sourceType") == "git" and _official_repo(source.get("source")):
                channel = _git_channel(GITHUB, _market_ref(config), CODEX_BRANCH)
            elif plugin_id == "worklog-codex@worklog-codex-local" and source.get("sourceType") == "local":
                root = (config.parent / "worklog/codex").resolve()
                market = source.get("source")
                local_market = _local_path(market, config) if isinstance(market, str) and market else None
                if installed_path and root == local_market and root in installed_path.parents:
                    relative = installed_path.relative_to(root).parts
                    match = LEGACY_CODEX_ROOT.fullmatch(relative[1]) if len(relative) == 3 else None
                    if match and relative[0] == "releases" and relative[2] == "worklog-panel" and match[1] == version:
                        channel = {"kind": "release", "source": RELEASES_PAGE, "archive_id": match[2]}
            evidence = {"config_paths": [str(config)], "plugin_id": plugin_id,
                        "installed_path": str(installed_path) if installed_path else None}
            if isinstance(entry.get("enabled"), bool):
                evidence["enabled"] = entry["enabled"]
            revision = None
            content = [evidence.get("installed_path"), evidence.get("enabled")]
            if channel["kind"] == "git" or "archive_id" in channel:
                root = _codex_cache_root(config, plugin_id)
                cached = [path.resolve() for path in (root / entry["version"], root / "local") if path.is_dir()]
                evidence["cache_paths"] = [str(path) for path in cached]
                content.extend(_installation_digest(path) for path in (installed_path, *cached))
                git_root = installed_path.parent
                if channel["kind"] == "git" and (git_root / ".git").exists():
                    try:
                        candidate = _update_git(git_root, "rev-parse", "HEAD")
                    except SOURCE_ERRORS:
                        candidate = ""
                    revision = candidate if REVISION.fullmatch(candidate) else None
            yield _installation("codex", config.parent.resolve() / plugin_id, version, channel, evidence,
                                revision=revision, content=content)


def _dsh_resolution(home, config, environ, selector, version, inventory):
    pnpm = next((path for path in (config.parent / "node_modules/.pnpm/lock.yaml",
                                  config.parent / "pnpm-lock.yaml") if path.is_file()), None)
    if pnpm is not None or inventory is not None:
        try:
            native = _object(inventory(config) if inventory is not None else
                             _dsh_inventory(home, config, environ, pnpm, selector, version))
        except SOURCE_ERRORS:
            return None, pnpm
        return native.get("resolved") if native.get("version") == version else None, pnpm
    lock = config.parent / "package-lock.json"
    packages = _object(_metadata(lock).get("packages"))
    dependency = _object(_object(packages.get("")).get("dependencies")).get(DSH_PACKAGE)
    package = _object(packages.get(f"node_modules/{DSH_PACKAGE}"))
    if dependency == selector and package.get("version") == version and isinstance(package.get("resolved"), str):
        return package["resolved"], lock
    return None, None


def _dsh_installations(home, configs, environ, inventory):
    for config in configs:
        dependency = _object(_metadata(config).get("dependencies"))
        if DSH_PACKAGE not in dependency:
            continue
        package = config.parent / f"node_modules/{DSH_PACKAGE}"
        manifest = _metadata(package / "package.json")
        if manifest.get("name") != DSH_PACKAGE:
            continue
        selector = dependency[DSH_PACKAGE]
        version = manifest.get("version")
        if not isinstance(version, str):
            version = None
        evidence = {"config_paths": [str(config)], "installed_path": str(package.resolve())}
        channel = {"kind": "unknown"}
        if isinstance(selector, str) and len(selector) <= 256:
            if re.fullmatch(r"[=v ]*" + VERSION_NUMBER + r"(?:[-+][0-9A-Za-z.+-]+)?", selector.strip()):
                channel = {"kind": "fixed", "selector": selector.strip()}
            elif _stable_version(version, "dsh"):
                official = _release_asset_url(f"dsh-v{version}", _dsh_tarball(version))
                npm_selector = _npm_selector(selector)
                if selector == official or npm_selector:
                    resolved, lock = _dsh_resolution(home, config, environ, selector, version, inventory)
                    if selector == resolved == official:
                        channel = {"kind": "release", "source": RELEASES_PAGE}
                    elif npm_selector and resolved == _npm_tarball(version):
                        channel = {"kind": "registry", "source": NPM, "selector": selector}
                    if lock is not None:
                        evidence["lock_paths"] = [str(lock)]
                elif selector.endswith(".tgz"):
                    archive = _local_path(selector, config)
                    if archive and archive.is_file():
                        channel = {"kind": "release", "source": RELEASES_PAGE, "archive_path": str(archive)}
        content = None
        if "archive_path" in channel:
            content = [_file_digest(Path(channel["archive_path"])), _installation_digest(package.resolve())]
        anchor = config.parent.resolve() / f"node_modules/{DSH_PACKAGE}"
        yield _installation("dsh", anchor, version, channel, evidence, content=content)


def _opencode_git(selector, config):
    source, delimiter, fragment = selector.partition("#")
    ref, separator, subdirectory = fragment.partition("::path:")
    if not (delimiter and separator and subdirectory == "gui/opencode"):
        return None
    if _official_repo(source):
        return GITHUB, _git_channel(GITHUB, ref, "main").get("ref", ref)
    if source.startswith("git+file://"):
        path = _local_path(source[4:], config)
        if path:
            return str(path), _git_channel(str(path), ref, "main").get("ref", ref)
    return None


def _opencode_locks(home, environ):
    root = Path(environ.get("XDG_CACHE_HOME", home / ".cache")).expanduser() / "opencode/npm"
    for path in sorted(root.glob("git-*/*/package-lock.json")):
        packages = _object(_metadata(path).get("packages"))
        selector = _object(_object(packages.get("")).get("dependencies")).get(OPENCODE_PACKAGE)
        package = _object(packages.get(f"node_modules/{OPENCODE_PACKAGE}"))
        resolved = package.get("resolved")
        if not isinstance(resolved, str) or not isinstance(selector, str):
            continue
        expected, installed = _opencode_git(selector, path), _opencode_git(resolved, path)
        if expected and installed and expected[0] == installed[0] and REVISION.fullmatch(installed[1]):
            if re.fullmatch(r"[a-f0-9]{7,40}", expected[1]) and not installed[1].startswith(expected[1]):
                continue
            version = package.get("version")
            installed_path = path.parent / f"node_modules/{OPENCODE_PACKAGE}"
            manifest = _metadata(installed_path / "package.json")
            if (_stable_version(version, "opencode") and manifest.get("name") == OPENCODE_PACKAGE
                    and manifest.get("version") == version):
                yield selector, installed[1], version, str(path.resolve()), str(installed_path.resolve())


def _opencode_installations(home, configs, environ, inventory):
    git_configs = {}
    for config in configs:
        document = _metadata(config, jsonc=True)
        settings = [setting for key in ("plugin", "plugins")
                    for setting in (document[key] if isinstance(document.get(key), list) else [])]
        for setting in settings:
            selector = opencode_selector(setting)
            if not isinstance(selector, str):
                continue
            git = _opencode_git(selector, config)
            try:
                recognized = (git is not None and git[0] == GITHUB) or opencode_worklog(setting, config)
            except (*SOURCE_ERRORS, AttributeError, RuntimeError):
                continue
            if not recognized:
                continue
            if git:
                git_configs.setdefault(git, {}).setdefault(config, set()).add(selector)
                continue
            path = _local_path(selector, config) if selector.startswith(("file:", "/", "./", "../")) else None
            version = _metadata(path / "package.json").get("version") if path else None
            evidence = {"config_paths": [str(config)], "installed_path": str(path) if path else None,
                        "installed": path is not None}
            fixed = re.fullmatch(OPENCODE_PACKAGE + r"@v?" + VERSION_NUMBER, selector)
            channel = {"kind": "fixed", "selector": selector} if fixed else {"kind": "unknown"}
            yield _installation("opencode", path or (config.parent / OPENCODE_PACKAGE),
                                version if isinstance(version, str) else None, channel, evidence)

    locks = list(_opencode_locks(home, environ)) if git_configs else []
    for (source, ref), registrations in git_configs.items():
        selectors = set().union(*registrations.values())
        candidates = [item for item in locks if item[0] in selectors]
        revisions = {(commit, version) for _, commit, version, _, _ in candidates}
        scopes = {}
        if len(revisions) > 1:
            for config, configured in registrations.items():
                try:
                    output = inventory(config) if inventory is not None else _opencode_inventory(home, config, environ)
                except SOURCE_ERRORS:
                    continue
                if not isinstance(output, str):
                    continue
                for prefix, selector in re.findall(
                    rf"(?m)^[ \t]*{OPENCODE_PACKAGE}[ \t]+([a-f0-9]{{7,40}})[ \t]+(\S+)[ \t]*$", output
                ):
                    if selector not in configured:
                        continue
                    matches = {(commit, version) for raw, commit, version, _, _ in candidates
                               if raw == selector and commit.startswith(prefix)}
                    if len(matches) == 1:
                        scopes.setdefault(matches.pop(), set()).add(config)
            revisions = set(scopes)
        channel = _git_channel(source, ref, "main")
        if source != GITHUB and channel["kind"] != "fixed":
            channel = {"kind": "unknown"}
        if not revisions and channel["kind"] == "git":
            channel = {"kind": "unknown"}
        ordered = sorted(revisions, key=lambda pair: (min(map(str, scopes.get(pair, registrations))), pair))
        for index, (revision, version) in enumerate(ordered or [(None, None)]):
            configs_for_revision = scopes.get((revision, version), registrations)
            evidence = {"config_paths": sorted(map(str, configs_for_revision)), "installed": revision is not None,
                        "lock_paths": sorted({path for _, commit, _, path, _ in candidates if revision in (None, commit)}),
                        "installed_paths": sorted({path for _, commit, _, _, path in candidates if revision == commit})}
            anchor = f"{source}#{ref}"
            if index:
                anchor += f"@{min(map(str, configs_for_revision))}:{index}"
            content = [_installation_digest(Path(path)) for path in evidence["installed_paths"]]
            yield _installation("opencode", anchor, version, channel, evidence, revision=revision, content=content)


def _file_digest(path):
    try:
        return sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _runtime_files(root, *, ignore_pycache=True):
    return {path.relative_to(root) for path in root.rglob("*")
            if (path.is_file() or path.is_symlink())
            and (not ignore_pycache or "__pycache__" not in path.relative_to(root).parts)}


def _installation_digest(root):
    digest = sha256()
    try:
        for relative in sorted(_runtime_files(root)):
            digest.update(os.fsencode(relative))
            path = root / relative
            data = os.fsencode(os.readlink(path)) if path.is_symlink() else path.read_bytes()
            digest.update(sha256(data).digest())
    except OSError:
        return None
    return digest.hexdigest()


def _skill_installations(home, configs):
    public = home / ".agents/skills/worklog"
    candidates = [public, *(config.parent / "skills/worklog" for config in configs)]
    for path in dict.fromkeys(candidates):
        try:
            skill = path.resolve()
        except (OSError, RuntimeError):
            continue
        cli = skill / "scripts/worklog.py"
        if not ((skill / "SKILL.md").is_file() or cli.is_file()):
            continue
        manifest = _metadata(skill / "scripts/release-version.json")
        version = manifest.get("version")
        if not parse_version(version):
            version = None
        channel = {"kind": "unknown"}
        evidence = {"config_paths": [str(path)], "installed_path": str(skill)}
        content = _installation_digest(skill)
        if path == public and cli.is_file() and (skill / "SKILL.md").is_file():
            product = product_version(manifest)
            if product:
                product_channel = ({"kind": "product", "source": RELEASES_PAGE}
                                   if manifest["deliveryProfile"] == "release" else {"kind": "fixed"})
                yield _installation("product", skill, product, product_channel, evidence, content=content)
                channel = {"kind": "managed_component"}
            else:
                channel = {"kind": "release", "source": RELEASES_PAGE}
        yield _installation("cli", skill, version, channel, evidence, content=content)


def _config_path(path, home):
    path = os.fspath(path)
    if path == "~":
        return home
    if path.startswith("~/"):
        return home / path[2:]
    return Path(path).expanduser().absolute()


def discover_installations(home=None, *, config_paths=None, environ=None,
                           codex_inventory=None, opencode_inventory=None, dsh_inventory=None):
    """Return one JSON-compatible row per actual installation.

    `config_paths` maps host names to extra registered configuration paths. A
    supplied `environ` controls effective host paths, including the OpenCode
    cache. An explicit home uses its own default paths when `environ` is omitted.
    Inventory callbacks receive the associated config Path and return
    the native Codex installed list, OpenCode listing text or DSH dependency row.
    """
    if environ is None:
        environ = os.environ if home is None else {"PATH": os.environ.get("PATH", os.defpath)}
    home = Path(home) if home is not None else Path.home()
    home = home.expanduser().resolve()
    config_paths = config_paths or {}
    configs = {
        host: list(dict.fromkeys(_config_path(path, home)
                                 for path in [*host_config_paths(host, home, environ=environ), *config_paths.get(host, ())]))
        for host in ("codex", "dsh", "opencode")
    }
    groups = (
        _codex_installations(home, configs["codex"], environ, codex_inventory),
        _dsh_installations(home, configs["dsh"], environ, dsh_inventory),
        _opencode_installations(home, configs["opencode"], environ, opencode_inventory),
        _skill_installations(home, configs["codex"]),
    )
    installations = {}
    for group in groups:
        for row in group:
            path = row["evidence"].get("installed_path")
            # DSH physical paths may include the installed version; the row
            # keeps its profile-based ID while aliases are merged here.
            key = (row["component"], path) if path and row["component"] == "dsh" else row["installation_id"]
            if key not in installations:
                installations[key] = row
                continue
            existing = installations[key]
            for field in ("config_paths", "lock_paths"):
                additional = row["evidence"].get(field, [])
                if additional:
                    existing["evidence"][field] = sorted(set(existing["evidence"].get(field, []) + additional))
            if existing["component"] != "cli" and existing["channel"] != row["channel"]:
                existing["channel"] = {"kind": "unknown"}
                existing["fingerprint"] = sha256(f"{existing['fingerprint']}:{row['fingerprint']}".encode()).hexdigest()
    return list(installations.values())


def _git_command(repository, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    return ["git", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
            "-C", os.fspath(repository), *args], env


def _update_git(repository, *args):
    command, env = _git_command(repository, *args)
    return _native(command, repository, env).strip()


def _download_git_branch(repository, source, branch):
    command, env = _git_command(repository, "fetch", "--depth=1", "--no-tags", "--quiet", "--", source, branch)
    isolated_process_group = os.name == "posix"
    with subprocess.Popen(command, cwd=repository, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                          errors="replace", start_new_session=isolated_process_group) as process:
        try:
            _, stderr = process.communicate(timeout=GIT_FETCH_TIMEOUT)
        except subprocess.TimeoutExpired:
            # Stop the remote helper and index-pack along with Git before discarding this attempt.
            if isolated_process_group:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                process.kill()
            process.stderr.close()
            process.wait()
            return f"单次下载超过 {GIT_FETCH_TIMEOUT} 秒。"
        if process.returncode:
            return stderr.strip()[-1000:] or f"Git 退出码 {process.returncode}。"
    return None


def fetch_git_ref(repository, source, ref):
    """Fetch the official branch into one isolated Git repository."""
    if source != GITHUB or ref not in (CODEX_BRANCH, "main"):
        raise ValueError("Unrecognized workLog Git update channel")
    branch = f"refs/heads/{ref}"
    repository = Path(repository)
    for _ in range(GIT_FETCH_ATTEMPTS):
        # A killed shallow fetch can leave a lock or partially written pack behind.
        with TemporaryDirectory(prefix="worklog-git-fetch-", dir=repository.parent) as directory:
            attempt = Path(directory) / "git"
            attempt.mkdir()
            _update_git(attempt, "init", "--bare", "--quiet")
            detail = _download_git_branch(attempt, source, branch)
            if detail is None:
                _update_git(attempt, "update-ref", branch, "FETCH_HEAD")
                _update_git(attempt, "symbolic-ref", "HEAD", branch)
                repository.rmdir()
                attempt.rename(repository)
                return
    raise GitFetchError(f"无法下载 Git 分支 {branch}，已尝试 {GIT_FETCH_ATTEMPTS} 次。\n{detail}")


def read_git_ref(source, ref, paths):
    """Read JSON files at one Git branch tip without checking out the repository."""
    branch = f"refs/heads/{ref}"
    if source != GITHUB:
        if isinstance(source, (os.PathLike, str)) and Path(source).is_dir():
            revision = _update_git(source, "rev-parse", "--verify", f"{branch}^{{commit}}")
            if not REVISION.fullmatch(revision):
                raise ValueError("Invalid Git revision")
            return revision, {path: json.loads(_update_git(source, "show", f"{revision}:{path}")) for path in paths}
        raise ValueError("Unrecognized Git repository")
    with TemporaryDirectory(prefix="worklog-update-git-") as repository:
        fetch_git_ref(repository, source, ref)
        return read_git_ref(repository, ref, paths)


def _read_url(url):
    request = Request(url, headers={"User-Agent": "workLog"})
    with urlopen(request, timeout=8) as response:
        return response.read()


def _read_registry():
    return json.loads(_read_url(f"{NPM}/{DSH_PACKAGE}"))


def _npm_constraint(raw):
    match = re.fullmatch(r"([~^]|[<>]=?|=)?v?([0-9]+|[xX*])(?:\.([0-9]+|[xX*]))?(?:\.([0-9]+|[xX*]))?", raw)
    if not match:
        return None
    operator = match[1] or "="
    parts = []
    for value in match.groups()[1:]:
        if value is None or value in ("x", "X", "*"):
            break
        parts.append(int(value))
    if not parts:
        return lambda version: operator not in ("<", ">")
    count = len(parts)
    minimum = tuple(parts + [0] * (3 - count))

    def increment(index):
        return (*minimum[:index], minimum[index] + 1, *((0,) * (2 - index)))

    upper = increment(count - 1)
    if operator == "<":
        return lambda version: version < minimum
    if operator == "<=":
        return (lambda version: version <= minimum) if count == 3 else (lambda version: version < upper)
    if operator == ">":
        return (lambda version: version > minimum) if count == 3 else (lambda version: version >= upper)
    if operator == ">=":
        return lambda version: version >= minimum
    if operator == "~":
        upper = increment(min(count - 1, 1))
    elif operator == "^":
        upper = increment(next((index for index, value in enumerate(parts) if value), count - 1))
    elif count == 3:
        return lambda version: version == minimum
    return lambda version: minimum <= version < upper


def _npm_selector(selector):
    if len(selector) > 256:
        return None
    selector = selector.strip()
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]*", selector) and not _npm_constraint(selector):
        return ("tag", selector)
    clauses = []
    for clause in selector.split("||"):
        clause = re.sub(r"(\S+)\s+-\s+(\S+)", r">=\1 <=\2", clause.strip())
        clause = re.sub(r"([<>=^~]+)\s+", r"\1", clause)
        conditions = [_npm_constraint(part) for part in clause.split()] or [_npm_constraint("*")]
        if any(condition is None for condition in conditions):
            return None
        clauses.append(conditions)
    return ("range", lambda version: any(all(condition(version) for condition in clause) for clause in clauses))


def _registry_target(metadata, selector):
    if not isinstance(metadata, dict) or metadata.get("name") != DSH_PACKAGE or not isinstance(metadata.get("versions"), dict):
        raise ValueError("Invalid npm registry result")
    mode, selection = _npm_selector(selector)
    versions = metadata["versions"]
    if mode == "tag":
        versions = {tag: versions.get(tag) for tag in [_object(metadata.get("dist-tags")).get(selection)]}
    candidates = []
    for version, manifest in versions.items():
        number = _stable_version(version, "dsh")
        if number is None or (mode == "range" and not selection(number)):
            continue
        manifest = _object(manifest)
        dist = _object(manifest.get("dist"))
        url = dist.get("tarball")
        if manifest.get("name") == DSH_PACKAGE and manifest.get("version") == version and url == _npm_tarball(version):
            target = {"version": version, "asset_url": url}
            integrity = dist.get("integrity")
            if isinstance(integrity, str) and re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", integrity):
                target["integrity"] = integrity
            candidates.append((number, target))
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def _release_asset(release, tag, name):
    assets = release.get("assets")
    if not isinstance(assets, list):
        return None
    return next((asset for asset in assets if isinstance(asset, dict) and asset.get("name") == name
                 and asset.get("browser_download_url") == _release_asset_url(tag, name)
                 and asset.get("state", "uploaded") == "uploaded"), None)


def _release_target(component, release):
    if release.get("draft") is not False or release.get("prerelease") is not False:
        return None
    tag = release.get("tag_name")
    if component == "dsh":
        if not isinstance(tag, str) or not tag.startswith("dsh-v"):
            return None
        version = tag[5:]
        name = _dsh_tarball(version)
    else:
        version = tag
        name = f"worklog-skill-{tag}.zip" if component == "cli" else f"worklog-codex-gui-{str(tag)[10:]}-full.zip"
    if _stable_version(version, component) is None:
        return None
    asset = _release_asset(release, tag, name)
    if asset is None:
        return None
    target = {"version": version, "release_url": f"{RELEASES_PAGE}/tag/{tag}", "asset_url": asset["browser_download_url"]}
    digest = asset.get("digest")
    if isinstance(digest, str) and re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        target["sha256"] = digest[7:]
    return target


def _release_digest(target, release, read_asset):
    if target.get("sha256"):
        return target["sha256"]
    checksum = _release_asset(release, release["tag_name"], "SHA256SUMS")
    if checksum is None:
        return None
    filename = re.escape(target["asset_url"].rsplit("/", 1)[-1])
    text = read_asset(checksum["browser_download_url"]).decode("utf-8")
    matches = re.findall(rf"(?m)^([a-fA-F0-9]{{64}})[ \t]+\*?{filename}$", text)
    return matches[0].lower() if len(matches) == 1 else None


def _match_skill_archive(skill, data):
    expected = set()
    with ZipFile(BytesIO(data)) as archive:
        for item in archive.infolist():
            relative = PurePosixPath(item.filename)
            if (len(relative.parts) < 2 or relative.parts[0] != "worklog" or ".." in relative.parts
                or relative.as_posix() != item.filename or item.filename in expected or item.is_dir()
                or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)):
                return False
            expected.add(item.filename)
            installed = skill.joinpath(*relative.parts[1:])
            if installed.is_symlink() or not installed.is_file() or installed.read_bytes() != archive.read(item):
                return False
    scripts = {Path(name).relative_to("worklog/scripts") for name in expected if name.startswith("worklog/scripts/")}
    return ({"worklog/SKILL.md", "worklog/scripts/worklog.py", "worklog/scripts/release-version.json"} <= expected
            and _runtime_files(skill / "scripts") == scripts)


def _match_codex_archive(row, data):
    root = f"worklog-codex-gui-{row['installed_version'][10:]}"
    name = f"{root}/sha256.json"
    with ZipFile(BytesIO(data)) as archive:
        if archive.namelist().count(name) != 1:
            return False
        raw_index = archive.read(name)
    if sha256(raw_index).hexdigest()[:16] != row["channel"]["archive_id"]:
        return False
    index = _object(json.loads(raw_index))
    if not {CODEX_MANIFEST, "worklog-panel/server.py"} <= index.keys():
        return False
    expected = {}
    for name, digest in index.items():
        if not name.startswith("worklog-panel/"):
            continue
        relative = PurePosixPath(name).relative_to("worklog-panel")
        if not relative.parts or ".." in relative.parts or not isinstance(digest, str):
            return False
        if relative != PurePosixPath(".mcp.json"):
            expected[Path(relative)] = digest
    evidence = row["evidence"]
    for path in [evidence["installed_path"], *evidence.get("cache_paths", [])]:
        directory = Path(path)
        if _runtime_files(directory) - {Path(".mcp.json")} != expected.keys():
            return False
        if any((directory / relative).is_symlink() or _file_digest(directory / relative) != digest
               for relative, digest in expected.items()):
            return False
    return True


def _match_dsh_archive(package, archive_path, expected_digest, *, exact=False):
    try:
        data = Path(archive_path).read_bytes()
        if sha256(data).hexdigest() != expected_digest:
            return False
        names = set()
        with open_tar(fileobj=BytesIO(data), mode="r:gz") as archive:
            for member in archive:
                relative = PurePosixPath(member.name)
                if not relative.parts or relative.parts[0] != "package" or ".." in relative.parts:
                    return False
                if member.isdir():
                    continue
                if len(relative.parts) < 2 or not member.isfile() or relative in names:
                    return False
                names.add(relative)
                installed = package.joinpath(*relative.parts[1:])
                if ((exact and installed.is_symlink()) or not installed.is_file()
                        or installed.read_bytes() != archive.extractfile(member).read()):
                    return False
        return (PurePosixPath("package/package.json") in names
                and (not exact or _runtime_files(package, ignore_pycache=False) ==
                     {name.relative_to("package") for name in names}))
    except (OSError, TarError, EOFError):
        return False


def _matches_release(row, current, release, read_asset):
    component = row["component"]
    channel = row["channel"]
    if component == "dsh":
        path = channel.get("archive_path")
        if path is None:
            return True
        digest = _release_digest(current, release, read_asset)
        return bool(digest and _match_dsh_archive(Path(row["evidence"]["installed_path"]), path, digest))
    data = read_asset(current["asset_url"])
    if current.get("sha256") and sha256(data).hexdigest() != current["sha256"]:
        raise ValueError("Release asset digest mismatch")
    if component == "cli":
        return _match_skill_archive(Path(row["evidence"]["installed_path"]), data)
    return _match_codex_archive(row, data)


def _git_target(component, channel, read_git):
    paths = [CODEX_CATALOG, CODEX_MANIFEST] if component == "codex" else [OPENCODE_MANIFEST]
    revision, documents = read_git(channel["source"], channel["ref"], tuple(paths))
    if not isinstance(revision, str) or not REVISION.fullmatch(revision):
        raise ValueError("Invalid Git revision")
    if component == "codex":
        catalog = _object(documents[CODEX_CATALOG])
        entries = catalog.get("plugins")
        manifest = _object(documents[CODEX_MANIFEST])
        registered = [item for item in entries if _object(item).get("name") == "worklog-codex"] if isinstance(entries, list) else []
        if (catalog.get("name") != "worklog-codex" or len(registered) != 1
            or _object(registered[0].get("source")).get("source") != "local"
            or _object(registered[0].get("source")).get("path") not in ("./worklog-panel", "worklog-panel")
            or manifest.get("name") != "worklog-codex"):
            raise ValueError("Invalid Codex Marketplace metadata")
        version = f"gui-codex-v{manifest.get('version')}"
    else:
        manifest = _object(documents[OPENCODE_MANIFEST])
        if manifest.get("name") != OPENCODE_PACKAGE:
            raise ValueError("Invalid OpenCode plugin metadata")
        version = manifest.get("version")
    if _stable_version(version, component) is None:
        raise ValueError("Invalid Git package version")
    return {"version": version, "revision": revision, "ref": channel["ref"]}


def query_updates(installations, *, git_reader=None, releases=None, registry=None, asset_reader=None):
    """Check each inventory row and return the installed state, channel and target.

    Loaders can be injected for offline verification. Git receives source, ref
    and a tuple of manifest paths and returns a revision and manifest mapping.
    Releases and registry loaders take no arguments, and the asset reader
    receives an official asset URL and returns bytes.
    """
    git_reader = lru_cache(maxsize=None)(git_reader or read_git_ref)
    asset_reader = lru_cache(maxsize=None)(asset_reader or _read_url)

    @lru_cache(maxsize=1)
    def release_snapshot():
        try:
            listings = (releases or github_releases)()
            if isinstance(listings, (dict, str, bytes)):
                raise ValueError("Invalid GitHub Releases response")
            data = list(listings)
            if not all(isinstance(release, dict) for release in data):
                raise ValueError("Invalid GitHub Releases response")
            return data, None
        except QUERY_ERRORS as error:
            return None, error

    @lru_cache(maxsize=1)
    def registry_snapshot():
        try:
            return (registry or _read_registry)(), None
        except QUERY_ERRORS as error:
            return None, error

    results = []
    failed_downloads = {}
    for row in installations:
        result = {**row, "status": "manual", "target": None, "message": "无法确认当前安装的版本或来源，请手动核对。"}
        results.append(result)
        component = row["component"]
        installed = row["installed_version"]
        channel = row["channel"]
        kind = channel["kind"]
        if kind == "fixed":
            result.update(status="locked", message="当前安装固定在指定版本或 Git ref。")
            continue
        if kind == "managed_component":
            result.update(status="managed_component", message=None)
            continue
        version = _stable_version(installed, component)
        if kind == "unknown" or version is None:
            continue
        try:
            if kind == "git":
                branch = channel["source"], channel["ref"]
                if branch in failed_downloads:
                    result.update(status="failed", message=failed_downloads[branch])
                    continue
                try:
                    target = _git_target(component, channel, git_reader)
                except GitFetchError as error:
                    failed_downloads[branch] = str(error)
                    result.update(status="failed", message=str(error))
                    continue
            elif kind == "registry":
                metadata, error = registry_snapshot()
                if error is not None:
                    raise error
                target = _registry_target(metadata, channel["selector"])
            elif kind == "product":
                metadata, error = release_snapshot()
                if error is not None:
                    raise error
                candidates = [(release["tag_name"], asset) for release in metadata
                              if release.get("draft") is False and release.get("prerelease") is False
                              and (asset := product_asset(release))]
                latest = max(candidates, key=lambda item: parse_version(item[0]), default=None)
                if latest is None:
                    continue
                tag, asset = latest
                target = {"version": tag, "release_url": f"{RELEASES_PAGE}/tag/{tag}",
                          "asset_url": asset["browser_download_url"]}
            elif kind == "release":
                metadata, error = release_snapshot()
                if error is not None:
                    raise error
                candidates = [(candidate, release) for release in metadata if (candidate := _release_target(component, release))]
                current = next(((candidate, release) for candidate, release in candidates if candidate["version"] == installed), None)
                if current is None or not _matches_release(row, *current, asset_reader):
                    result["channel"] = {"kind": "unknown"}
                    continue
                target, target_release = max(candidates, key=lambda item: _stable_version(item[0]["version"], component))
                if _stable_version(target["version"], component) > version:
                    digest = _release_digest(target, target_release, asset_reader)
                    if digest:
                        target["sha256"] = digest
            else:
                continue
        except QUERY_ERRORS as error:
            message = f"查询安装渠道失败（HTTP {error.code}）。" if isinstance(error, HTTPError) else "无法读取安装渠道的更新信息。"
            result.update(status="failed", message=message)
            continue
        if target is not None and _stable_version(target["version"], component) > version:
            result.update(status="update_available", target=target, message=None)
        else:
            result.update(status="up_to_date", message="当前安装渠道暂无可用新版。")
    return results
