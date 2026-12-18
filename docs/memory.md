# Memory

RE Bench's model doesn't retrain or change. Instead it keeps a notebook, the same way Claude's memory works:

- **Notes.** After every finished or failed run, the model takes one short extra turn (about 30–40 s, same
  model, no reload) to write up to 4 lessons. There are two kinds:
  - **Project notes:** facts about that project's target. Example: how to reach the phone's console.
  - **General lessons:** techniques or mistakes that apply to any target. Example: an STM32 prescaler
    pitfall.

  Near-duplicates are skipped. If a note turns out to be wrong, the model can correct it.
- **What a new run sees.** Every new run starts with all of its project's notes, plus the 10 general lessons
  that best match the task. All general lessons are shown while there are 10 or fewer.
- **recall.** A tool that searches every earlier task, answer, finding and note, across all projects (SQLite
  FTS5). The model uses it when something looks familiar.
- **remember.** A tool the model can call mid-run to save something important straight away.

## Memory page

Shows every note, who wrote it (you or the AI), which run it came from and how often it has been used. You can:
- edit or delete any note;
- add your own, for a project or for all projects. Example: "hardware is on the ThinkPad bridge";
- switch memory off. When it's off, runs neither read nor write notes, and recall is disabled.

A wrong note misleads every later run, so check it from time to time. The run page shows the notes each run
saved, in its last step.

## Notes on benchmarks

Bench runs create a new project each time, so project notes never carry over between bench runs. General
lessons do. That's the point, but it also means a bench score with memory on measures memory plus the model.
For a clean comparison, switch memory off on the Memory page during the bench.
