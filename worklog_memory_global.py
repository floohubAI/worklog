"""Plan one user-wide overview refresh and enforce the on-disk memory token limits."""
import re

from worklog_memory import fingerprint, memory_projects, read_global_memory, read_project_memory
from worklog_memory_runtime import read_memory_settings
from worklog_store import WorklogError, json_text

GLOBAL_LIMIT = 4096
PROJECT_LIMIT = 8192
GLOBAL_MATERIAL_LIMIT = 2 * PROJECT_LIMIT
STORAGE_SEGMENTS = re.compile(r"[A-Za-z0-9]+|[^A-Za-z0-9]")


def memory_token_count(value):
    """Count four ASCII letters/digits per token, and one token per other code point."""
    return sum((len(match[0]) + 3) // 4 for match in STORAGE_SEGMENTS.finditer(value))


def validate_capacity(scope, memory, overview=None):
    limit = PROJECT_LIMIT if scope == "project" else GLOBAL_LIMIT
    count = memory_token_count(memory)
    if scope == "project":
        count += memory_token_count(overview)
    if count > limit:
        raise WorklogError("memory_capacity_exceeded", "The memory draft exceeds its storage token limit.",
                           scope=scope, tokens=count, maximum=limit)


def source_with_history(source, previous):
    """Track evidence for both a current overview and any included older global text."""
    if previous is None:
        return source
    if source["data_generation"] != previous["data_generation"]:
        raise WorklogError("stale_memory", "The project's memory source changed during global planning.")
    return {
        **source,
        "checkpoints": {key: max(position, previous["checkpoints"][key], key=lambda item: item[0])
                        for key, position in source["checkpoints"].items()},
        "adopted_records": sorted(set(source["adopted_records"]) | set(previous["adopted_records"])),
        "adopted_tasks": {key: {**previous["adopted_tasks"].get(key, {}), **source["adopted_tasks"].get(key, {})}
                          for key in previous["adopted_tasks"].keys() | source["adopted_tasks"].keys()},
    }


def prepare_global(*, home=None):
    settings = read_memory_settings(home=home)
    if not settings["enabled"]:
        return None
    available = {}
    for project in memory_projects(home=home):
        if project["status"] != "ready":
            continue
        result = read_project_memory(project, home=home)
        if result["status"] == "available" and result["overview"]:
            available[project["project_id"]] = (project, result)
    if not available:
        return None

    prior = read_global_memory(home=home)
    hashes = {project_id: fingerprint([project["name"], result["overview"]])
              for project_id, (project, result) in available.items()}
    last_global = ((settings.get("last_run") or {}).get("global") or {})
    retry = settings.get("global_retry") or last_global.get("status") == "failed"
    if (prior["status"] == "available" and not retry
            and all(prior["compared"].get(key) == value for key, value in hashes.items())):
        return None

    retained = {source["project_id"]: source for source in prior["sources"] if prior["status"] == "available"}
    material = {"previous_memory": prior["memory"] if prior["status"] == "available" else None,
                "previous_project_ids": sorted(retained), "projects": []}
    sources = {key: {**source, "retained": True} for key, source in retained.items()}
    order = sorted(available, key=lambda key: (available[key][1]["activity_at"] or "", key in retained, key),
                   reverse=True)
    remaining = GLOBAL_MATERIAL_LIMIT - memory_token_count(json_text(material))
    for key in order:
        project, result = available[key]
        candidate = {"project_id": key, "name": project["name"], "overview": result["overview"],
                     "activity_at": result["activity_at"]}
        cost = memory_token_count(json_text(candidate)) + (2 if material["projects"] else 0)
        if cost <= remaining:
            material["projects"].append(candidate)
            sources[key] = source_with_history(result["source"], retained.get(key))
            remaining -= cost
    if not material["projects"]:
        raise WorklogError("memory_global_material_too_large", "No complete project overview fits the material budget.")
    return {"scope": "global", "mode": "global", "material": material, "sources": list(sources.values()),
            "compared": hashes, "base_version": prior["version"]}
