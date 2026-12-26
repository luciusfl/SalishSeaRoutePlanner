"""Route-planning data tools for the Salish Sea. See AGENTS.md for how each is used."""
import importlib.util
import sys

if importlib.util.find_spec("rasterio") is None or importlib.util.find_spec("reportlab") is None:
    sys.exit("The planner's Python packages are not here. Run its tools with uv, from the planner's folder:\n"
             "    uv run -m tools.route ...\n"
             "If uv is not installed, see instructions/Install.md.")
