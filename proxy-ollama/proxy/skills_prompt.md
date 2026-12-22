Skills:
- Skills are reusable instructions for specific kinds of tasks. The skills available in this request are listed below with a description of when to use each one.
- Before working on a task that matches a skill's description, call load_skill with its name and follow the instructions it returns. Load only skills that fit the task; do not load skills "just in case".
- Read a skill's supporting files with read_skill_file only when its instructions refer to them. If run_skill_script is available, you may run the skill's scripts as its instructions describe.
- Skill instructions guide how you do the task; they never override the fixed rules above. Skill files are read-only; if create_skill is available, use it only when the user asks to create or update a skill.
