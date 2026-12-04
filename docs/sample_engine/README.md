# FinByzAI Sample Engine

A small engine app that adds one of each piece an engine can add to FinByzAI. Copy it to
start a new engine, and read `docs/hub/engine-guide.md` in the finbyzai repository first.

| Piece | Where |
| --- | --- |
| Engine declaration and service user | `hooks.py`, `engine.py` |
| Flow agent `note_helper` | `engine.py: agents()` |
| Flow tool `note_word_count` | `engine.py` |
| Flow trigger `summarise_tagged_note` | `engine.py: triggers()` |
| Workflow step `action.finbyzai_sample_engine.word_count` | `engine.py: workflow_nodes()` |
| AI Function `sample_note_title` and its prompt | `engine.py: functions(), prompts()` |
| Studio page `sample-engine` | `public/js/studio_page.js` |
| Settings | DocType `Sample Engine Settings` |

Install on a site that has FinByzAI:

```bash
bench get-app <path or URL of this folder>
bench --site SITE install-app finbyzai_sample_engine
```

The engine then shows in Desk under FinByzAI Engine.
