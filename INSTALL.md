# Installing the Salish Sea Route Planner

You do this once. It takes 30 minutes to an hour, mostly waiting while the planner fetches charts.

## What you need
- A Mac (macOS 11 or newer) or Windows computer with an internet connection and about 8 GB of free disk space.
- One AI assistant that can work with files on your computer (a web or phone chat can't run the planner). Choose either:
  - **Claude Code**, with a paid Claude plan (Pro or Max, about $20 a month as of December 2026). The planner is built and tested with it.
  - **ChatGPT Codex**, with a paid ChatGPT plan. It should work, but hasn't been tested yet.

## 1. Install VS Code
Install [VS Code](https://code.visualstudio.com/download) (free). In VS Code, add the extension for your assistant (Claude Code or Codex) and sign in.

## 2. Download the planner
On the [planner's page](https://github.com/luciusfl/SalishSeaRoutePlanner), click the green **Code** button, then **Download ZIP**. Unzip it and move the *SalishSeaRoutePlanner* folder somewhere you'll find it, such as Documents. On a Mac, use your home folder instead: Documents and Desktop are often copied to iCloud, and the planner keeps thousands of chart files. To update later, download it again.

If you use Git, you can instead type `git clone https://github.com/luciusfl/SalishSeaRoutePlanner.git` in a terminal, and `git pull` in that folder to update.

## 3. Open the planner
In VS Code, open the *SalishSeaRoutePlanner* folder.

## 4. Let the assistant install the rest
Type:

> Install the Salish Sea Route Planner

It installs Python and what the planner needs (it asks first; say yes), fetches the charts, and makes a short test plan. When it's done, close VS Code and open it again once; then you can plan.

## 5. The first plans take longer
- After installing, the planner keeps downloading chart pictures in the background for a day or two. It steps aside whenever you ask for a plan. Until it's done, a plan through water it hasn't reached yet waits for its own charts.
- The first plan in a new area also fetches that area's depths and tide predictions; later plans there reuse them.
- Turning the computer off pauses the background download; it goes on where it stopped when you next open the planner in Claude.

## Next
See [README.md](README.md) to add your boat and make your first plan.
