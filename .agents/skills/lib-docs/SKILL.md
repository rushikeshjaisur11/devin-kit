---
name: lib-docs
description: Use before calling any third-party library API (pandas, pyspark, google-adk, langchain, langgraph, sqlalchemy, pydantic, etc.). There is no internet, so this reads signatures and docstrings from the exact installed version instead of guessing from memory.
---

# Library docs from the installed version (offline)

Your training memory may describe a different version of the library. The installed package, at the
version the repo pins, is the only truth.

`<skill>` = this skill's folder (repo install: `.agents/skills/lib-docs`).

```bash
python <skill>/scripts/lib_doc.py pandas                       # installed vs pinned version, public API
python <skill>/scripts/lib_doc.py pandas.DataFrame.merge        # signature + docstring + file:line
python <skill>/scripts/lib_doc.py google.adk.agents.LlmAgent    # class: init signature + methods
python <skill>/scripts/lib_doc.py pyspark.sql.functions.window --source
python <skill>/scripts/lib_doc.py langgraph --find checkpoint   # grep def/class names, no import
```

## Rules
- Check the API before writing a call you are not 100% sure about, especially for fast-moving
  libraries (google-adk, langchain, langgraph, pydantic v1 vs v2, pyspark).
- If the installed version differs from the pinned one, install the pinned one
  (`pip install -r requirements.txt`). Don't upgrade packages or add new ones.
- If a method you remember is missing or its signature differs, follow the installed version.
  Don't add compatibility shims for other versions.
- If the docstring marks something deprecated, use the replacement it names.
- Prefer patterns already used in this repo: `git grep -n "<api_name>"` shows working examples.
