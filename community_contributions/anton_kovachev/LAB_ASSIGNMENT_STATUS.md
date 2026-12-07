# Lab assignment status

Scope: the 13 notebooks in this contribution folder. I compared each notebook's
assignment prompt with its edited cells and the corresponding notebook under
`labs/`.

These are source-level findings, not proof of successful execution. Notebook
outputs were cleared, and I did not run cells that may make paid model calls or
create cloud resources.

| Lab | Status | Evidence and remaining work |
|---|---|---|
| [Week 1 Day 2](./week1day2.ipynb) | Partially done | Adds DeepSeek, Sol and free-model trials and a score table. Each candidate is run once, so the “consistently 15/25” requirement and cheapest qualifying model are not established. |
| [Week 1 Day 4](./week1day4.ipynb) | Partially done | Adds a Gemini model and records provider/token details. No changed prompt-shortening experiment or comparison demonstrating preserved accuracy is present. |
| [Week 1 Day 4 CPU](./week1day4cpu.ipynb) | Partially done | Adds retry handling and a local Gemma 3 1B sample. It does not show prompt-shortening experiments or a comparative accuracy/cost result. |
| [Week 1 Day 5 Lab 2](./week1day5_lab2.ipynb) | Partially done | Switches the model to Nemotron, but the assignment asks for comparisons with other models; no multi-model comparison is implemented. |
| [Week 2 Day 1](./week2day1.ipynb) | Partially done | Loads and prints the short wording, and uses it in both the baseline and payout-tool agents. It does not create a distinct third experiment against the full wording or vary `WRONGFUL_DECLINE` and rescore. |
| [Week 2 Day 2](./week2day2.ipynb) | Partially done | Adds customer-profile and verdict-note tools and configures a researcher subagent. The knowledge tool returns the entire JSON file instead of searching query words; the subagent lacks the assigned Qdrant/customer-memory tool set. The profile files are now present under `data/evals/even_harder/customer_profiles/`, but the two tools use inconsistent relative paths, so the profile section may fail depending on the notebook working directory. |
| [Week 2 Day 3](./week2day3.ipynb) | Implemented (core) | Adds rejection status/note to graph state, returns the handler note to the agent, routes rejected approvals back for review, and includes a CLM-1011 example. The second-computer stretch task is not evidenced. |
| [Week 2 Day 4](./week2day4.ipynb) | Implemented (core) | Adds `score_run` and connects it after `work_claim` to return aggregate run metrics. A Postgres checkpointer is configured for the stretch, but a restart/resume run is not evidenced. |
| [Week 2 Day 5](./week2day5.ipynb) | To do | The assignment asks to add short policy wording as a configuration option. No `policy_wording_short` configuration choice is present in the edited code. |
| [Week 2 Day 5 Free](./week2day5free.ipynb) | To do | No short-wording option or two-model routing implementation is present in the edited code. |
| [Week 3 Day 1](./week3day1.ipynb) | To do | The contributed paid-route notebook edits AWS setup checks. The course assignment is a one-page discovery note (and optionally an architecture decision record); neither is included. |
| [Week 3 Day 2 Lab 1](./week3day2_lab1.ipynb) | Partially done | Adds an `after_model` hook that checks `record_decision` payouts and can stop an excessive payout. The requested bypass examples, improvement iterations and repeat with Luna are not evidenced. |
| [Week 3 Day 4 Lab 1](./week3day4_lab1.ipynb) | To do / not in this lab | This notebook ends with teardown and has no assignment section. The course's held-out evaluation comparison is for Lab 2, which is not included in this contribution folder. |

## Summary

- Core assignment code is present for Week 2 Days 3 and 4.
- The remaining assignments are partial or not implemented in the edited cells.
- Week 2 Day 2 needs its profile files and consistent paths before that section can run.
- “Implemented” above means the requested core code is present; it does not mean
  the notebook was executed successfully.
