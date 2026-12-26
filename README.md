# Salish Sea Route Planner

A new way of planning a passage. Instead of filling in forms and comparing tide tables, forecasts and charts, you talk to the planner in plain words. An AI assistant (an LLM, such as Claude) ties together everything that goes into a passage plan: your boat, the route, the wind, the tidal currents, the tidal gates, depths, bridges, anchorages and marinas. Think of it as a bunch of elves at your service that never will complain. The intended audience are cruisers, not racers with a little bit of aptiude for software engineering. PredictWind optimized for the Salish Sea. You ask for what you want, and you can steer it in any direction. For example:

> Plan a trip from Sidney to Nanaimo for tomorrow. Recommend best departure time.

Or, for a longer trip:

> Plan Shilshole to Port Townsend to tomorrow. Recommend departure time.

Or, a multi-day trip:

> Create a plan from Shilshole Bay to Echo Bay. Spread over 2 days. ETA 2 days from now.

Once the first plan is done, you can change it as you like: "Leave an hour later", "Go west of Vashon Island", "What if I motor when the wind drops below 5 knots?", "Stop at Port Ludlow for lunch." For more complicated questions, it may write code behind the scenes to implement your custom plan request. That gives it the ultimate flexibility. The planner is aimed at people who already use tools like Claude Code, and perhaps VS Code (free), but that isn't a requirement.

It covers the whole Salish Sea: Puget Sound, Hood Canal, the San Juan and Gulf Islands, the Strait of Juan de Fuca and the Strait of Georgia.

Sample plans, made from prompts like those above, are in the [SamplePlans](SamplePlans) folder: [Sidney to Nanaimo](SamplePlans/Sidney-Nanaimo.pdf), [Shilshole to Port Townsend](SamplePlans/Shilshole-Port-Townsend.pdf), [La Conner to Spencer Spit](SamplePlans/La-Conner-Spencer-Spit.pdf), [Shilshole to Echo Bay in two days](SamplePlans/Shilshole-Echo-Bay.pdf) and [Oak Harbor to Nanaimo in three days](SamplePlans/Oak-Harbor-Nanaimo.pdf).

**Not for navigation.** The plan uses forecasts and models, and they can be wrong. Check the official charts, the Coast Pilot and the marine forecast before you go.

## Free as in free beer
The planner is free, has no ads and never will, has no trackers, does not employ fingerprinting, needs no account or sign-in (other than for Claude or ChatGPT), and uses official sources wherever they exist: NOAA, the National Weather Service, Environment Canada and the Canadian Hydrographic Service. The wind forecasts are NOAA's models, fetched through Open-Meteo, and the marina details come partly from OpenStreetMap. Download of data honors rate limits as documented by the various data providers. Stale data in the local cache our automatically updated as needed.

The only thing you need is the AI assistant you talk to: for the best experience, a subscription to Claude or ChatGPT of about $20 a month (pricing as of December 2026) is recommended. However, token use mostly comes from reading and writing in the conversation, so a plan run is cheap while code changes and hand-built routes cost more, so a free subscription may work.

## What's in a plan
- **Timing**: Departure and arrival time, with sunrise or sunset next to the arrival when you'd arrive in the dark.
- **Polar diagram**: Your boat's optional polar accounts for its speed at different forecasted wind angles, as well as the reduced distance made good (VMG) from tacking.
- **Warnings**: gale warnings and small craft advisories, strong wind and gusts, fast wind changes, wind against tide.
- **Departure Window**: Hourly departures of the day, with wind and tidal current for each, so you can pick the best that gets you to the destination fastest. Where the route goes through a channel too shallow at low tide (Swinomish Channel), only the departures that reach it with enough water are listed; if none does, the plan says so.
- **Tidal Gates**: On the route (Admiralty Inlet, Tacoma Narrows, Deception Pass, the San Juan passes and others), the current when you pass, and the slack before and after.
- **Depth**: every course line is checked against the charts, so the route keeps the depth you set for your boat.
- **Clearances**: Clearance of bridges and cables at the tide when you pass, against your mast height.
- **Anchorages along route**: anchorages and mooring buoys near the route, for shelter: the anchorages from the US Coast Pilot and the Canadian Sailing Directions, and the public mooring buoys of Washington State Parks, BC Parks and Parks Canada. Each is rated for the forecast wind, from great to not advised. An anchorage is offered only if it's deep enough at low tide, and a buoy only if the boat is short enough for it.
- **Marinas**: Info of marinas at the start, at the end and along the way, as a fallback if things don't go to plan: VHF channel, phone, fuel, pump-out and their web site.

The plan comes as a PDF file. If you ask it for a stand-alone single page HTML page, then it will publish this as well.

## Getting started
[INSTALL.md](INSTALL.md) explains how to download the planner and set it up.

## Add your boat
The planner comes set up for Chance, a Tartan 4100. To plan for your own boat, tell the assistant about it, for example:

> Add my boat, a Catalina 34: draft 5.6 ft, mast height above the water 50 ft, and she makes about 6 knots.

It asks for anything it still needs. Your boat's speed can come two ways:
- **A polar diagram** (a table of how fast she sails at each wind angle and wind strength) gives the most accurate times. If you have one as a spreadsheet, put it in the *boats* folder inside the planner folder, and say its name: "Its polar diagram is the file Catalina 34 Polar in the boats folder."
- **One average speed**, as in the example above, if you have no polar diagram.

You can keep several boats. Say "Use the Tartan 4100" to switch, or "Which boat is selected?" to check.

## Make a plan
Open the planner folder in the assistant (see [INSTALL.md](INSTALL.md)) and ask in your own words:

> Plan a passage from Shilshole Bay Marina to Port Townsend, leaving tomorrow at 8 am.

It finds a route that keeps you in deep water, checks the official marine forecasts and warnings, and gives you the plan as a PDF and as an interactive chart.

Your plans are kept in the *plans* folder inside the planner folder, on your computer only.

## Good to know
- US waters are covered best. In Canadian waters the depth check needs the Canadian chart service, which doesn't always answer: the plan says when a leg couldn't be checked, and then you check it on the Canadian chart.
- The wind forecast reaches about 3 days ahead in fine detail, and up to 16 days in coarse detail. Plan again close to departure: the forecast gets better.
- Curious how it works? Ask the assistant, or read *Design.md* and the *design* folder in the planner folder (written for programmers).
- Seattle's sailing community has plenty of technical talent, so the goal is to run this as an open-source project—inviting contributions, expanding coverage, and iterating with Claude Code or Codex.
- The planner uses about 20K lines of Python code.
