ALTER TABLE tasks ADD COLUMN paused_from_status TEXT
    CHECK (paused_from_status IN ('TODO', 'IN_PROGRESS'));

UPDATE tasks SET paused_from_status = 'IN_PROGRESS' WHERE status = 'PAUSED';

CREATE TABLE task_tags (
    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    name TEXT NOT NULL CHECK (length(name) > 0),
    PRIMARY KEY (task_id, name)
);

CREATE INDEX task_tags_by_name ON task_tags (name, task_id);
