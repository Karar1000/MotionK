"""MotionK Studio: an agent does the work, a person steers it.

Both sides share one session: a folder with the footage, the results ("takes") and one log of events.
The agent writes to it through the MCP tools in `tools.py`; the person sees it in a local web page
(`server.py`, `ui.html`) and answers there. Nothing leaves the machine."""
from .store import Session, sessions_root
