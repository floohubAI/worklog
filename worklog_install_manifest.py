"""Validate frozen delivery metadata and on-disk workLog resources."""

from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from tarfile import open as open_tar
from zipfile import ZipFile


LEGACY_COMPONENTS = ("skill", "codex", "dsh", "opencode")
COMPONENTS = (*LEGACY_COMPONENTS, "agy")
COMMIT = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
VERSION = re.compile(r"v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
CHANNELS = {
    "skill": {"skill-zip"},
    "codex": {"local-marketplace", "marketplace", "codex-zip"},
    "dsh": {"local-tgz", "tgz", "dsh-tgz", "npm"},
    "opencode": {"local-git", "git"},
    "agy": {"agy-zip"},
}


def digest(body):
    return sha256(body).hexdigest()


def json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def digests(files):
    return {name: digest(body) for name, body in files.items()}


def validate_path(name):
    if not isinstance(name, str) or not name or any(mark in name for mark in ("\\", "\0")):
        raise ValueError("清单含无效的文件路径。")
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or path.as_posix() != name or not path.parts:
        raise ValueError(f"清单含无效的文件路径 {name}。")
    return path


def validate_files(files):
    if not isinstance(files, dict) or not files:
        raise ValueError("清单缺少文件摘要。")
    for name, expected in files.items():
        validate_path(name)
        if not isinstance(expected, str) or not DIGEST.fullmatch(expected):
            raise ValueError(f"文件 {name} 缺少有效的 SHA-256。")


def dsh_compatibility(package):
    """Read a DSH declaration, including exact versions in older delivery archives."""
    engines = package.get("engines", {})
    if not isinstance(engines, dict):
        raise ValueError("DSH 插件的 engines 声明无效。")
    if "dsh" not in engines:
        peers = package.get("peerDependencies", {})
        if not isinstance(peers, dict) or any(
            name == "@deepseek-ai/dsh" or name.startswith("@deepseek-ai/dsh-") for name in peers
        ):
            raise ValueError("DSH 插件不得通过 peerDependencies 限定宿主版本。")
        return {}
    rule = engines["dsh"]
    versions = [version.strip() for version in rule.split("||")] if isinstance(rule, str) else []
    if not versions or not all(
        re.fullmatch(VERSION.pattern + r"(?:-[A-Za-z0-9]+(?:\.[A-Za-z0-9]+)*)?", version) for version in versions
    ):
        raise ValueError("旧版 DSH 插件的宿主版本声明无效。")
    return {"versions": versions}


def read_manifest(path):
    manifest = json.loads(path.read_bytes())
    if manifest["schema"] not in {2, 3} or manifest["profile"] not in {"local-test", "release"}:
        raise ValueError("此安装程序需要第二版或第三版 workLog 交付清单。")
    if not VERSION.fullmatch(manifest["productVersion"]) or not COMMIT.fullmatch(manifest["sourceCommit"]):
        raise ValueError("产品版本或交付源码提交无效。")
    if not all(isinstance(manifest[key], str) and manifest[key] for key in ("deliveryBatch", "runtimeBatch")):
        raise ValueError("清单缺少交付批次或运行时兼容标识。")
    components = manifest["components"]
    required = LEGACY_COMPONENTS if manifest["schema"] == 2 else COMPONENTS
    if components.keys() != set(required):
        raise ValueError("清单缺少完整的组件声明。")
    for name, entry in components.items():
        if (entry["channel"] not in CHANNELS[name] or not VERSION.fullmatch(entry["version"])
                or not COMMIT.fullmatch(entry["sourceCommit"]) or not isinstance(entry["source"], str)
                or not entry["source"] or not isinstance(entry["compatibility"], dict)):
            raise ValueError(f"{name} 的渠道、版本、源码提交或兼容声明无效。")
        if entry["bundle_skill"] is not (name == "dsh"):
            raise ValueError(f"{name} 的 bundle_skill 与统一安装规则不符。")
        validate_path(entry["path"])
        validate_files(entry["files"])
        if name == "codex":
            validate_files(entry["marketplaceFiles"])
        if name == "dsh" and entry["compatibility"]:
            compatibility = entry["compatibility"]
            versions = compatibility.get("versions")
            if (set(compatibility) != {"versions"} or not isinstance(versions, list)
                    or not versions or not all(isinstance(version, str) for version in versions)):
                raise ValueError("旧版 DSH 清单的宿主版本声明无效。")
        if name == "opencode" or entry["channel"] == "marketplace":
            if not COMMIT.fullmatch(entry["revision"]):
                raise ValueError(f"{name} 清单缺少固定的 Git 提交。")
        checksum = "treeSha256" if entry["channel"] in {"local-marketplace", "marketplace"} else "sha256"
        if not DIGEST.fullmatch(entry[checksum]):
            raise ValueError(f"{name} 清单缺少有效的资源摘要。")
    if manifest["schema"] == 3:
        agy = components["agy"]
        standalone = manifest["standalone"]["agy"]
        if (agy["sourceCommit"] != manifest["sourceCommit"] or agy["compatibility"] != {"registration": "plugin"}
                or standalone != {"version": agy["version"], "bundle_skill": True,
                                  "zip": agy["path"], "sha256": agy["sha256"]}):
            raise ValueError("Agy 的同批组件与配套独立 ZIP 声明不一致。")
    return manifest


def resolve_local(root, relative):
    path = root / validate_path(relative)
    if path.resolve(strict=True) != path:
        raise ValueError(f"交付资源路径不可使用符号链接 {path}。")
    return path


def tree_files(root, *, ignore_cache=True):
    if root.resolve(strict=True) != root or not root.is_dir():
        raise ValueError(f"不是有效的普通软件目录 {root}。")
    files = {}
    for parent, directories, names in os.walk(root):
        parent = Path(parent)
        for name in [*directories, *names]:
            path = parent / name
            if path.is_symlink():
                raise ValueError(f"软件目录包含符号链接 {path}。")
        if ignore_cache and "__pycache__" in directories:
            directories.remove("__pycache__")
        for name in names:
            path = parent / name
            if not path.is_file():
                raise ValueError(f"软件目录包含非普通文件 {path}。")
            files[path.relative_to(root).as_posix()] = path.read_bytes()
    return files


def check_files(files, expected, label):
    missing = expected.keys() - files.keys()
    extra = files.keys() - expected.keys()
    changed = {key for key in expected.keys() & files.keys() if digest(files[key]) != expected[key]}
    if missing or extra or changed:
        differences = ", ".join(sorted(missing | extra | changed)[:4])
        raise ValueError(f"{label} 的文件清单或摘要不符（{differences}）。")


def archive_files(path, *, prefix="", tar=False):
    files = {}
    with (open_tar(path, "r:gz") if tar else ZipFile(path)) as archive:
        for member in (archive if tar else archive.infolist()):
            name = member.name if tar else member.filename
            is_directory = member.isdir() if tar else member.is_dir()
            if is_directory:
                continue
            ordinary = member.isfile() if tar else stat.S_IFMT(member.external_attr >> 16) in (0, stat.S_IFREG)
            if not ordinary or not name.startswith(prefix):
                raise ValueError(f"档案包含无效文件 {name}。")
            relative = name[len(prefix):]
            validate_path(relative)
            if relative in files:
                raise ValueError(f"档案包含重复文件 {name}。")
            if tar:
                with archive.extractfile(member) as stream:
                    files[relative] = stream.read()
            else:
                files[relative] = archive.read(member)
    return files
