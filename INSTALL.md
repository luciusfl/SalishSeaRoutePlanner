# Installing the Salish Sea Route Planner

This sets up the planner on your computer, once. It takes about half an hour, most of it the planner fetching the charts while you wait (step 4).

## What you need
- **A Mac or Windows computer** with an internet connection.
- **About 5 GB of free disk space**, for the planner's local caches of charts, depths, tide predictions and forecasts.
- **An AI assistant that can work with files on your computer.** The planner runs on your computer, so a chat on the web or on your phone can't make a plan:
- **Claude Code**, part of a paid Claude plan (Pro or Max, about $20 a month as of December 2026). This is what the planner is built and tested with.
- ChatGPT's **Codex** (with a paid ChatGPT plan) reads the same instruction file (AGENTS.md) and should work as well, but it has not been tested with the planner yet.
- **Git** (optional), to download the planner and get its updates with one command. Without it, download it as a ZIP file instead.

## 1. Visual Studio Code
Install [VS Code](https://code.visualstudio.com/downloadand) and install either the Claude Code, or ChatGPT Codex extension from within VS Code. Sign in with your Claude or ChatGPT account. All tools are free.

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

## 3. Open the planner
In VS Code choose the *SalishSeaRoutePlanner* folder.

## 4. Let Claude install the rest
Type:

> Install the Salish Sea Route Planner

Claude checks for Python 3.13 or newer and installs it, including all dependencies the planner uses. It asks you before it installs anything; say yes. Then it fetches charts pilot guides, etc..., primes local caches, and prepares the route finder, which takes up to one hour, and makes a short test plan. After that it starts a slow download of chart pictures for the whole Salish Sea, which runs quietly in the background for a night or two, steps aside whenever you ask for a plan, and makes later plans faster.

## 5. The local caches: the first plans take a little longer
When NOAA or the Canadian Hydrographic Service updates a chart, the planner fetches that chart again by itself, the next time a plan needs it.

## Next
See [README.md](README.md) to add your boat and make your first plan.
