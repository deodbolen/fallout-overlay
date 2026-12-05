# Local Yes Man skills — format only

Skills are trusted local procedural documents, not executable plugins. This
increment does not select skills, inject instructions into model requests,
filter tools, or change permissions. No live Yes Man module imports the loader.

Each immediate child directory contains one `SKILL.md`:

```markdown
---
name: example-skill
description: A short description of when this procedure is useful.
---

# Procedure

Markdown instructions go here.
```

The initial frontmatter is a deliberately small YAML string subset: exactly
`name` and `description`, one scalar per line. Plain strings, YAML single-quoted
strings (with doubled quote escaping), and JSON-compatible double-quoted strings
are supported. Blank lines and comments are allowed. Collections, block scalars,
tags, anchors, unknown fields, duplicate keys, and non-string scalars are rejected.
Quote descriptions containing a colon followed by a space. This is not a general
YAML parser; unsupported YAML fails explicitly. There are no YAML dependencies.

`name` is a lowercase hyphenated identifier of at most 64 characters; description
is nonempty printable text of at most 1024 characters. Nonempty UTF-8 Markdown
instructions follow the closing delimiter and remain unchanged. Directory names
normally match skill names, but metadata names determine uniqueness.

`scripts/yes_man_skills.py` exposes:

- `discover(directory=DEFAULT_DIRECTORY)`: immutable `Skill` records sorted by
  directory name. Missing roots return an empty list; invalid skills and duplicate
  metadata names raise errors rather than being silently skipped.
- `load_skill(directory, *, trusted_root=DEFAULT_DIRECTORY)`: read one immediate
  child of that trusted root. Each record has `name`, `description`, `instructions`,
  and an absolute `path` to its source file.

The default root is this repository's `skills/` directory. Callers may supply
another explicitly trusted local directory; trust in its ownership and contents
is the caller's responsibility. Discovery is nonrecursive. Symlinked entries,
outside-root paths, special files, invalid UTF-8, and terminal control characters
are rejected. Files are capped at 64 KiB; discovery at 128 skills and 512 directory
entries. Loading never creates or changes files, performs network requests,
imports skill code, expands includes, or launches commands. Markdown is returned
as text only and never grants authorization to use tools.

Run the isolated loader tests from the repository root:

```sh
python3 -m unittest discover -s scripts -p test_yes_man_skills.py
```
