# Salish Sea Route Planner

Plan a passage by sailboat or powerboat by asking for it in plain words. An AI assistant, such as Claude, brings together your boat, the wind, tidal currents, depths, bridges, anchorages and marinas and 20K lines of Python code. Think of it as a bunch of elves at your service that never complain. It is made for cruisers, not racers.

> Plan a trip from Sidney to Nanaimo for tomorrow. Recommend best departure time.

> Create a plan from Shilshole Bay to Echo Bay. Spread over 2 days. ETA 2 days from now.

Then change it as you like: "Leave an hour later", "Go west of Vashon Island", "Stop at Port Ludlow for lunch".

- **Where:** the whole Salish Sea, from Puget Sound and Hood Canal through the San Juan and Gulf Islands to the Strait of Juan de Fuca and the Strait of Georgia.
- **Computer:** Windows and macOS (11 or newer) are both supported.
- **Sample plans:** [Sidney to Nanaimo](SamplePlans/Sidney-Nanaimo.pdf), [Shilshole to Port Townsend](SamplePlans/Shilshole-Port-Townsend.pdf), [La Conner to Spencer Spit](SamplePlans/La-Conner-Spencer-Spit.pdf), [Shilshole to Echo Bay in two days](SamplePlans/Shilshole-Echo-Bay.pdf), [Oak Harbor to Nanaimo in three days](SamplePlans/Oak-Harbor-Nanaimo.pdf), and more in [SamplePlans](SamplePlans).

**Not for navigation.** Forecasts and models can be wrong. Check the official charts, the Coast Pilot and the marine forecast before you go.

**For non-commercial use only.** Use the planner for your own cruising. Don't use it, or the plans it makes, for paid work or as part of a product or service you sell.

## What's in a plan
You get a PDF and an interactive chart, with:
- **Timing:** departure and arrival, from your boat's speed in the forecast wind and current
- **Warnings:** gales, small craft advisories, strong gusts, wind against tide
- **Departure window:** the day's departures compared, with the best one recommended
- **Tidal gates:** the current when you pass, and the slack before and after
- **Depth and clearance:** every course line checked against the charts, and bridges and cables against your mast height at that tide
- **Anchorages and mooring buoys:** rated for the forecast wind
- **Marinas:** VHF channel, phone, fuel and pump-out

## Getting started
1. **Install:** follow [INSTALL.md](INSTALL.md).
2. **Add your boat** (it comes set up for Chance, a Tartan 4100):
   > Add my boat, a Catalina 34: draft 5.6 ft, mast height above the water 50 ft, and she makes about 6 knots.

   > Add my boat, a powerboat: draft 3 ft, height above the water 14 ft, and she cruises at 12 knots.

   Your boat is taken as a sailboat unless you say it is a powerboat. For more accurate times under sail, give the assistant your boat's polar diagram (a table of her speeds) and it adds it to your boat's file. The file can hold several sail configurations, such as with and without a spinnaker: "Plan it with the spinnaker". With several boats, say "Use the Tartan 4100" to switch.
3. **Ask for a plan.** Plans are kept in the *plans* folder, on your computer only.

## Free as in free Beer
The planner is free and always will be, with no ads, no trackers, no sign-in, no fingerprinting. You only need an AI assistant: a Claude or ChatGPT subscription of about $20 a month (December 2026) is recommended.

## Good to know
- The data comes from official sources wherever they exist: NOAA, the National Weather Service, Environment Canada and the Canadian Hydrographic Service. Wind forecasts are NOAA's, by way of Open-Meteo; some marina details are from OpenStreetMap.
- The wind forecast is detailed for about 3 days and coarse up to 16. Plan again close to departure.
- US waters are covered best. The Canadian chart service doesn't always answer; the plan then says which legs to check yourself.
- This is meant as an open-source project, and contributions are welcome. The [instructions](instructions/) describe what the planner does; the [design](Design.md), written for programmers, describes how it does it, and why.

## Canadian Hydrographic Service notices
Some depths in Canadian waters come from the Canadian Hydrographic Service's NONNA data. Its licence asks for this notice:

> This product was made by the Salish Sea Route Planner and contains intellectual property of the Canadian Hydrographic Service (CHS) of the Department of Fisheries and Oceans. This product does not meet the requirements of the Navigation Safety Regulations, 2020 under the Canada Shipping Act, 2001. Charts and publications issued by or on the authority of CHS must be used to meet the requirements of those regulations. The copyright in the data are and remain the property of His Majesty the King in Right of Canada and shall not be sold, licensed, leased, assigned or given to a third party. The incorporation of CHS data in this product does not constitute an endorsement or an approval of this product by the Canadian Hydrographic Service, the Department of Fisheries and Oceans or His Majesty the King in Right of Canada.

Tides and currents in Canadian waters come from its web services. Their licence asks for this notice:

> This product is not to be used for navigation. This product was made by or for the User the Salish Sea Route Planner and contains intellectual property (Data) of the Canadian Hydrographic Service of the Department of Fisheries and Oceans. The copyrights in the Data are and remain the property of His Majesty the King in Right of Canada and shall not be sold, licensed, leased, assigned or given to a third party. The incorporation of the Data in this product does not constitute an endorsement or an approval of this product by the Canadian Hydrographic Service, the Department of Fisheries and Oceans or His Majesty the King in Right of Canada.
