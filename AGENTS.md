# Agents in this repository

- Run the checks in the README's Development section before you open
  a pull request.
- [skills/README.md](skills/README.md) lists the skills for building
  an app on neurokit and which one to load for each task.
- A new skill goes in `skills/<name>/SKILL.md`, gets a row in the
  table in `skills/README.md`, and links its how-to page.
  `python/tests/test_skills.py` checks all three.
- A skill links how-to pages, never repeats them. When a skill needs
  a fact no page has, add it to the page.
