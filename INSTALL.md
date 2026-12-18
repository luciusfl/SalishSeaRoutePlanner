# Installing the Salish Sea Route Planner

This sets up the planner on your computer, once. It takes a few minutes, plus the time the planner then needs to fill its local caches (see the last step).

## What you need
- **A Mac or Windows computer** with an internet connection.
- **About 5 GB of free disk space**, for the planner's local caches of charts, depths, tide predictions and forecasts.
- **An AI assistant that can work with files on your computer.** The planner runs on your computer, so a chat on the web or on your phone can't make a plan:
  - **Claude Code**, part of a paid Claude plan (Pro or Max, about $20 a month as of December 2026). This is what the planner is built and tested with.
  - ChatGPT's **Codex** (with a paid ChatGPT plan) reads the same instruction file (AGENTS.md) and should work as well, but it has not been tested with the planner yet.
- **Python 3.13 or newer**, the programming language the planner is written in. The assistant can install it for you (step 4).
- **Microsoft Edge or Google Chrome**, which the planner uses to make the PDF. Windows comes with Edge.
- **Git** (optional), to download the planner and get its updates with one command. Without it, download it as a ZIP file instead.

## 1. Get Claude Code
Install the [Claude desktop app](https://claude.com/download) and sign in. Claude Code is part of it. (If you already use Claude Code another way, that works too.)

## 2. Download the planner
Choose one of these two ways.

**With Git** (easier to update later). Open a terminal (Mac: the Terminal app; Windows: PowerShell or Git Bash), go to the folder where you want the planner, for example your Documents folder, and type:

```
cd Documents
git clone https://github.com/luciusfl/SalishSeaRoutePlanner.git
```

This makes a folder *SalishSeaRoutePlanner* with the planner in it. To get the newest version later:

```
cd Documents/SalishSeaRoutePlanner
git pull
```

Git is free from [git-scm.com](https://git-scm.com/downloads). On a Mac, typing `git` in the Terminal offers to install it.

**Without Git.** On the [planner's page](https://github.com/luciusfl/SalishSeaRoutePlanner), click the green **Code** button, then **Download ZIP**. Open the downloaded file and move the folder inside it, *SalishSeaRoutePlanner*, to a place you'll find again, such as your Documents folder. To update, download it again the same way.

## 3. Open the planner in Claude Code
In the Claude app, start Claude Code and choose the *SalishSeaRoutePlanner* folder.

## 4. Let Claude install the rest
Type:

> Install Python and all dependencies to run the Salish Sea route planner.

Claude checks for Python 3.13 or newer and installs it if needed, installs the program libraries the planner uses, checks that Edge or Chrome is there, and makes a short test plan. It asks you before it installs anything; say yes.

## 5. The local caches: the first plans take longer
The download holds only what can't be fetched again quickly. Everything else the planner fetches from NOAA, Environment Canada and the other sources the first time it needs it, and keeps on your computer: the chart data for the depth checks, the route finder's chart grid, depth grids, tide and current predictions, the Coast Pilot and the Canadian Sailing Directions.

Building these caches **can take hours** in all. It happens a piece at a time: the first plan in a new area waits while that area's charts are fetched and prepared, and later plans there are quick (a few minutes for a long passage). Some of the caches are fetched again after a week, as NOAA updates its charts weekly.

The servers are asked politely, a few requests at a time, so they don't take it for an attack. If one stops answering, the plan says what couldn't be checked; plan again later.

## Next
See [README.md](README.md) to add your boat and make your first plan.
