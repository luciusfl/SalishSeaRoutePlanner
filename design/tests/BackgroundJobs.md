# Test results: the background jobs

Part of [Testing](../Testing.md): the results of the tests of [BackgroundJobs](../BackgroundJobs.md), in the order they were made (each with its date). Record a new result here, at the end.

**Background download started again by a plan** (`prime.resume_background`), 2026-12-24, the start replaced by a stand-in: with one running, nothing; with no state, started; stopped on request, not; finished today, not; finished 31 days ago, started; less than 5 GB free, not.

**Chart fill as its own process** (`prime.start_fill`, `--status`), 2026-12-25: `python -m tools.prime` returned at once with the process id; a second start said it was running already; `--status` showed the last log lines while it ran, then "done" with the summary (6 min 4 s, 24 tiles already current, the CHS answers due again fetched); run again with `--here` after the background download had finished that night: 28 s, and the background download not started again.

**Logs trimmed** (`common.trim_log`, `trim_log_days`), 2026-12-25, on copies: background.log cut to 10 KB kept its last 9,975 bytes from a line start; service_log.txt cut to 5 days went from 2,341 to 1,994 lines, its tail unchanged; a missing file, no error.

**NONNA squares for the background download** (`prime.nonna_squares`), 2026-12-25: 3,549 squares, chosen in 6.6 s from the land tiles in git, the first ones around the Dodd Narrows line (49.13 N, 123.72 W); none wanted by plans yet.

**Setup fill started again by a plan** (`prime.resume_fill`), 2026-12-25, the start replaced by a stand-in: never run, nothing; done, nothing; cut off (state "started", no process), started with its options (`--no-names`); started and running, nothing; failed 2 h ago, nothing; failed 30 h ago, started. As its own process it ran at idle priority (Windows: Idle, as the background download), 1 min 56 s with the caches filled and the background download beside it.

**Data due refreshed in the background** (`common.PLAN`, `want_refresh`, tools/refresh.py, `Service.skip_after_failure_s`), 2026-12-25: with `PLAN` set, the BlueTopo tile scheme, due (7 days), was used as kept in 0.02 s with no request and put on the list; `refresh --run` then fetched it, ran the chart catalogue check and the depth sample step, and left nothing due and an empty list. A stored answer past its age, in a plan: its kept data at once, no request, on the list. A server with `skip_after_failure_s` (nothing listening on its port): the first request failed after 5.1 s and noted it down, the second failed at once ("not asked again for now"); clearing the note worked. pyflakes: no undefined names.
