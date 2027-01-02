"""Where a plan's figures come from, as their owners ask it to be said (the user, 2027-01-01).

- line(): the sources line at the end of every plan. NOAA asks to be credited where its data is passed on,
  and that changed data is not shown as official (tidesandcurrents.noaa.gov/disclaimers.html); Open-Meteo's
  licence, CC BY 4.0, for its name with a link and a link to the licence (open-meteo.com/en/licence);
  OpenStreetMap for its name (openstreetmap.org/copyright). Only what the plan used is named.
- CHS_TIDES_NOTICE: what the licence of the CHS tide and current service asks for, word for word, in a
  prominent place on what is made from its data (tides.gc.ca/en/licence-agreement).
"""
from __future__ import annotations

SSCOFS = "[NOAA SSCOFS](https://tidesandcurrents.noaa.gov/ofs/sscofs/sscofs_info.html)"
OPEN_METEO = "[Weather data by Open-Meteo.com](https://open-meteo.com/) ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/))"
OSM = "[© OpenStreetMap contributors](https://www.openstreetmap.org/copyright)"
# only the maker's name is ours: the planner's, never the user's
CHS_TIDES_NOTICE = (
    "This product is not to be used for navigation. This product was made by or for the User the Salish Sea Route "
    "Planner and contains intellectual property (Data) of the Canadian Hydrographic Service of the Department of "
    "Fisheries and Oceans. The copyrights in the Data are and remain the property of His Majesty the King in Right of "
    "Canada and shall not be sold, licensed, leased, assigned or given to a third party. The incorporation of the Data "
    "in this product does not constitute an endorsement or an approval of this product by the Canadian Hydrographic "
    "Service, the Department of Fisheries and Oceans or His Majesty the King in Right of Canada.")


def _and(names: list[str]) -> str:
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def line(model: bool, read: set[tuple[str, str]], winds: list[str], canadian: bool, marinas: bool) -> str:
    """The sources line, links as [name](address). model: SSCOFS gave currents; read: the station predictions
    read, (agency, "tides" or "currents"); winds: the wind models, best first; canadian: the route enters
    Canadian water, so its chart was used; marinas: some are listed."""
    def of(kind):
        return _and([a for a in ("NOAA", "CHS") if (a, kind) in read])
    cur = ([SSCOFS] if model else []) + ([f"{of('currents')} station predictions"] if of("currents") else [])
    parts = ([f"currents {_and(cur)}"] if cur else []) + ([f"tides {of('tides')}"] if of("tides") else [])
    parts += [f"wind {_and(winds)}, {OPEN_METEO}"] if winds else []
    parts += [f"charts {'NOAA and CHS' if canadian else 'NOAA'}"] + ([f"marinas {OSM}"] if marinas else [])
    owners = "NOAA or CHS" if canadian or any(a == "CHS" for a, _ in read) else "NOAA"
    return f"Sources: {'; '.join(parts)}. The plan is the planner's own calculation, not an official product of {owners}."


def of_plan(legs, read: set[tuple[str, str]], marinas: bool) -> dict:
    """{"sources": line() for a timed route, "chs_tides": whether it carries CHS_TIDES_NOTICE}, kept in the track."""
    from .ecmarine import canadian
    from .wind import MODEL_LABEL
    steps = [s for l in legs for s in l.steps]
    used = {s.wind_model or "" for s in steps}
    return {"sources": line(any((s.cur_source or "").startswith("SSCOFS") for s in steps), read,
                            [m for m in MODEL_LABEL.values() if any(m in u for u in used)],
                            any(canadian(s.lat, s.lon) for s in steps), marinas),
            "chs_tides": any(a == "CHS" for a, _ in read)}
