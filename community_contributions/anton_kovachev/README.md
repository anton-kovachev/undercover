# Anton Kovachev's lab contributions

This folder contains end-of-lab assignment work for the notebooks below. Status
and descriptions are based on notebook source review; the notebooks have not
been re-run to verify execution.

| Lab | Work and current status |
|---|---|
| [Week 1 Day 2](./week1day2.ipynb) | Adds DeepSeek, Sol and free-model trials with a score table. More repeated runs are needed to establish consistency and identify the cheapest qualifying model. |
| [Week 1 Day 4](./week1day4.ipynb) | Adds a Gemini model and provider/token reporting. The prompt-shortening comparison is not complete. |
| [Week 1 Day 4 CPU](./week1day4cpu.ipynb) | Adds retry handling and a local Gemma 3 1B sample. Prompt-shortening and comparative accuracy/cost results are still missing. |
| [Week 1 Day 5 Lab 2](./week1day5_lab2.ipynb) | Switches the agent to Nemotron. The requested comparison across multiple models is not implemented. |
| [Week 2 Day 1](./week2day1.ipynb) | Loads the concise policy wording and uses it with both the baseline and payout-tool agents. A separate comparison against the full wording and a `WRONGFUL_DECLINE` variation are still needed. |
| [Week 2 Day 2](./week2day2.ipynb) | Adds customer-profile and verdict-note tools plus a researcher subagent. Profile data and local paths are present; query-aware knowledge search and the assigned Qdrant/customer-memory tools remain incomplete. |
| [Week 2 Day 3](./week2day3.ipynb) | Implements core rejection feedback: stores the handler's note, returns it to the agent and routes rejected approvals back for review. Includes a CLM-1011 example; the second-computer stretch task is not evidenced. |
| [Week 2 Day 4](./week2day4.ipynb) | Adds `score_run` for aggregate run metrics and configures a Postgres checkpointer. A restart-and-resume demonstration is not evidenced. |
| [Week 2 Day 5](./week2day5.ipynb) | The concise-wording configuration option and improver experiment are not implemented yet. |
| [Week 2 Day 5 Free](./week2day5free.ipynb) | The concise-wording option and two-model routing are not implemented yet. |
| [Week 3 Day 1](./week3day1.ipynb) | Edits AWS setup checks. The assignment's discovery note, and optional architecture decision record, are not included. |
| [Week 3 Day 2 Lab 1](./week3day2_lab1.ipynb) | Adds an `after_model` hook that checks `record_decision` payouts and can stop an excessive payout. Bypass examples, improvement iterations and a repeat with Luna are not evidenced. |
| [Week 3 Day 4 Lab 1](./week3day4_lab1.ipynb) | No assignment work is present in this notebook; it ends with teardown. The held-out evaluation comparison belongs to Lab 2, which is not included here. |
