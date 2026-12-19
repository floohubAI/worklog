"""Install the checked shared Skill on a fresh native Marketplace install."""

from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

from panel_assets import INCOMPATIBLE, UNAVAILABLE, SharedResourceError, load_panel_assets, require_runtime_batch, user_skill_path
from worklog_release import parse_version, read_release_version


ROOT = Path(__file__).resolve().parent


def check_shared_skill(skill, manifest):
    require_runtime_batch(skill)
    expected = manifest["bundled_cli_version"]
    version = read_release_version(skill / "scripts/release-version.json")
    current, minimum = parse_version(version), parse_version(expected)
    if current is None or minimum is None or current < minimum:
        raise SharedResourceError(INCOMPATIBLE, f"请先升级公共 workLog CLI／Skill 到 {expected} 或兼容更新版本。")
    if manifest.get("bundle_skill") is False:
        if version != expected:
            raise SharedResourceError(INCOMPATIBLE, f"同批 Codex 插件需要公共 CLI／Skill {expected}。请重新安装本批交付件。")
        for name, digest in manifest["skill_files"].items():
            path = skill / name
            if path.resolve() != path or sha256(path.read_bytes()).hexdigest() != digest:
                raise SharedResourceError(INCOMPATIBLE, f"公共 CLI／Skill 文件不符：{name}。请重新安装本批交付件。")


def marketplace_panel_assets(surface):
    from worklog_install import InstallError, extract_skill, locked, validate_skill

    target = user_skill_path()
    skill = target.parent.resolve() / target.name
    legacy = Path(os.environ.get("WORKLOG_CODEX_SESSION_HOME", str(Path.home() / ".codex"))) / "skills/worklog"
    try:
        manifest = json.loads((ROOT / "release-version.json").read_text(encoding="utf-8"))
        expected = manifest["bundled_cli_version"]
        minimum = parse_version(expected)
        if minimum is None:
            raise InstallError("随包 CLI／Skill 版本无效。请重新安装插件。")
        with locked(skill.parent, ".worklog-install.lock"):
            if not os.path.lexists(skill):
                if os.path.lexists(legacy):
                    raise SharedResourceError(INCOMPATIBLE, "检测到旧路径的 workLog Skill。请按 Codex Marketplace 迁移说明处理。")
                if manifest.get("bundle_skill") is False or os.environ.get("WORKLOG_PUBLIC_SKILL_REQUIRED") == "1":
                    raise SharedResourceError(UNAVAILABLE, "缺少同批公共 CLI／Skill。请重新运行交付件中的安装程序。")
                # This is the same release archive used by the independent Skill installer.
                bundle = ROOT / "worklog-skill.zip"
                if sha256(bundle.read_bytes()).hexdigest() != manifest["skill_sha256"]:
                    raise InstallError("随包 CLI／Skill 校验失败。请重新安装插件。")
                with TemporaryDirectory(prefix=".worklog-marketplace-", dir=skill.parent) as temporary:
                    candidate = Path(temporary) / "candidate"
                    extract_skill(bundle, candidate)
                    validate_skill(candidate, expected)
                    load_panel_assets(candidate, "project")
                    candidate.rename(skill)
            check_shared_skill(skill, manifest)
            return load_panel_assets(skill, surface)
    except (OSError, InstallError, KeyError, ValueError, BadZipFile) as error:
        raise SharedResourceError(UNAVAILABLE, f"无法准备公共 workLog CLI／Skill。{error}") from error
