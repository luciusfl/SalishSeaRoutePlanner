# Installing the Salish Sea Route Planner

This sets up the planner on your computer, once. It takes about half an hour, most of it the planner fetching the charts while you wait (step 4).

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

> Install the Salish Sea Route Planner

Claude checks for Python 3.13 or newer and installs it if needed, installs the program libraries the planner uses, and checks that Edge or Chrome is there. It asks you before it installs anything; say yes. Then it fetches the charts of the whole Salish Sea, US and Canadian, and prepares them for the route finder, which takes about 15 to 30 minutes, and makes a short test plan.

## 5. The local caches: the first plans take a little longer
The download holds what can't be fetched again quickly: the Coast Pilot and the Canadian Sailing Directions, the anchorages, marinas and bridges. The charts are fetched in step 4. The rest the planner fetches the first time a plan needs it and keeps on your computer: depth grids for the shallow spots of a passage, tide and current predictions, forecasts. So the first plans take a few minutes longer than later ones.

When NOAA or the Canadian Hydrographic Service updates a chart, the planner fetches that chart again by itself, the next time a plan needs it.

The servers are asked politely, a few requests at a time, so they don't take it for an attack. If one stops answering, the plan says what couldn't be checked; plan again later.

## Next
See [README.md](README.md) to add your boat and make your first plan.
