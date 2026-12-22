"""Runtime modules shared by the Skill, Codex plugin, and report scheduler."""

SCHEDULE_FILES = (
    "worklog_context.py",
    "worklog_daily.py",
    "worklog_followup.py",
    "worklog_host_config.py",
    "worklog_memory.py",
    "worklog_memory_backend.py",
    "worklog_memory_codex.py",
    "worklog_memory_dsh.py",
    "worklog_memory_dsh_profile.json",
    "worklog_memory_global.py",
    "worklog_memory_opencode.py",
    "worklog_memory_runtime.py",
    "worklog_projects.py",
    "worklog_release.py",
    "worklog_runtime_files.py",
    "worklog_schedule.py",
    "worklog_store.py",
    "worklog_summaries.py",
    "worklog_update.py",
    "worklog_update_guard.py",
    "worklog_update_native.py",
    "worklog_update_sources.py",
    "worklog_weekly.py",
)

PANEL_MODULES = (
    "material_actions.py",
    "materials.py",
    "panel_assets.py",
    "panel_bridge.py",
    "panel_tools.py",
    "project_panel.py",
    "task_actions.py",
)

CODEX_FILES = SCHEDULE_FILES

SKILL_FILES = (
    *CODEX_FILES,
    "worklog.py",
    "worklog_memory_query.py",
    "worklog_submission.py",
    "worklog_upgrade.py",
    "schema.sql",
    "schema_context.sql",
    "schema_lifecycle.sql",
    "schema_v4.sql",
    "schema_v5.sql",
)
