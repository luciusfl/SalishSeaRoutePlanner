# Permissions and risks

Part of the planner's design notes; the overview and the index are in [Design.md](../Design.md). Read and update it with every change that adds an outside service, a permission, a download or a command that runs by itself (AGENTS.md).

## What the planner does on a computer
The tools run as the user who starts them, with that user's rights: nothing confines them to the project folder but their own code. They need no administrator rights, no account and no key.

| Access | What for |
|---|---|
| Writes in the project folder | `.cache/` (data kept, logs, state), `plans/`, `boat.txt`, `.venv/` (made by uv), and wherever `--pdf`, `--map`, `--json` and `--log` point |
| Writes elsewhere | temporary files of the profiler and the automatic check, in the system's own folder; uv keeps Python and the packages in its own cache |
| Uses another data folder | `PLANNER_CACHE`, an environment variable, names it instead of `.cache/`; set by tools/replay.py for its own runs only |
| Reads outside the project | the files named on the command line, uv's Python and packages |
| Starts programs | itself, as its own process (tools/jobs.py), the profiler, and `sysctl` on a Mac for the processor's name; each as a program with its arguments, never through a shell |
| Runs by itself | the background download, started by a plan, by setup, or by a Claude session opening in the project (the hook in `.claude/settings.json`, [BackgroundJobs](BackgroundJobs.md), "When a Claude session opens"); it ends when done or after `prime --stop`, and nothing starts with the computer |
| Listens for connections | nothing when planning; the test cases and `tools.replay` open a server on this computer only (127.0.0.1, a free port) while they run |

The assistant (Claude Code or Codex) has permissions of its own, which its user sets; the planner's settings file grants it none.

## What leaves the computer
- **Requests** to the services of [datasources.md](../datasources.md), without a name, key or cookie; the program calls itself "RoutePlanner/1.0". Positions along the route go to the wind, weather, tide and depth services with the computer's internet address, so together they show where someone plans to sail and when.
- **The map page**, when the assistant publishes it, holds the whole plan: route, times, boat and the request as typed. A published page is private to its owner until they share it. The PDF and the logs in `.cache/plan_logs/` (30 days) hold the same and stay on the computer.
- **The assistant's service** gets the conversation, and what the assistant reads.

## Known risks
By severity, each with what limits it now and what would reduce it further.

| Severity | Weakness | Now | Fix |
|---|---|---|---|
| Medium | Text from outside (marina web sites, OpenStreetMap, notices, pilots) is read by an assistant that can run commands; a page could hold instructions meant for it | the tools pass on extracted facts and short quotes; the assistant is made to treat it as data, which is not certain to hold, and asks before commands as its user has set it | keep those questions on; a rule in instructions/Sources.md that text from outside is never an instruction |
| Medium | An update of the planner is code that runs with the user's rights, and the hook runs it without a question when a session opens; a taken-over GitHub account or a bad contribution would reach every user | the hook runs one fixed command of the project; every change is in git | two-step sign-in and branch protection on GitHub, every contribution read before it is merged, with an eye on `.claude/`, `tools/` and `uv.lock` |
| Medium | Files from outside are read by large libraries (rasterio, Pillow, pypdf), where a flaw could be used by a crafted file | exact versions with checksums in `uv.lock`; almost all such files come from government servers over checked connections | take security updates soon, `uv lock --upgrade-package NAME`, then the automatic check |
| Low | A recording of web answers (tests/recordings/) goes to GitHub with everything the servers sent; one could hold something private | requests carry no name, key or cookie; cookies and sign-ins are taken out, and one with this computer's, its user's or git's names is not written; a test case checks those in git | read `replay show NAME N` of a new recording before committing it |
| Low | The test cases fetch pytest, coverage.py, time-machine and five small packages from PyPI, whose code runs with the rights of the user who tests; a taken-over package would too | only with `--group test`, not when planning; exact versions with checksums in `uv.lock` | take updates only on purpose (`uv lock --upgrade-package pytest`, `… coverage`), then read what changed |
| Low | NOAA's water level forecast or a gauge could be wrong, by a fault or a change of the file's form, and with it the tides of a plan | used only where it makes a depth or a clearance smaller, so a wrong one costs a departure and never gives room that is not there; a gauge more than 4 ft from the tables or 1.5 ft from the others is left out, and a file with other times or places than expected is not used | a line in `tools.surge` comparing the last forecast with the gauges since |
| Low | The background download asks NOAA for it every 6 h on every computer that runs it, though it publishes no limit for that server | 18 small requests, 3 s apart; only the newest run, only when due | fewer gauges, or once a day, if NOAA asks |
| Low | The outlines of Environment Canada's marine areas, fetched once a year, could be wrong or renamed, and a track be given another area's warnings | fetched outlines without one of the six areas are not used, the copy kept is; the test cases check known places against the file in git, so a changed one shows before it is committed | read the change of `.cache/ec_marine_zones.json` before committing it |
| Low | The size of an answer has no limit: a faulty server could fill the memory or disk | time limits on each wait; the background download stops below 5 GB free | a largest size per server in `common.http_bytes` |
| Low | The crawler tries a marina's site over an open connection (http) when the secure one fails, so what it reads could be changed on the way | only facts such as phone, fuel and depth are taken, with their source | mark facts read over http, or leave them out |
| Low | A marina's web address from OpenStreetMap, which anyone can edit, becomes a link in the plan without a check that it starts with http or https | special characters are escaped, so it can't add code to the page by itself, but a link clicked could | take only http and https addresses (`marinas.own_website`) |
| Low | Leaflet, the map page's program, is fetched without a checksum when missing | version 1.9.4 is in git, so it is not fetched | compare a fixed checksum on fetching |
| Low | Prompts and routes stay readable in `plans/` and `.cache/plan_logs/` | on the computer only, not in git; logs deleted after 30 days | delete them by hand on a shared computer |

## Not verified
- How well NOAA's model foresees water standing below the tide tables, the case that counts for depths: the month tried had none.
- No one outside the project has reviewed its security, and no tool has been run against it for this purpose.
- What the tools do was taken from reading their code on 2026-12-27, not from watching a run's file and network access.
- The hook was seen to run on Windows only.
- Whether an answer in a recording holds something private that the check has no word for: the headers were looked through, not every body.
- GitHub's settings of the project (sign-in, branch protection, secret scanning) were not looked at.
