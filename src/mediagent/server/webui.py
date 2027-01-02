"""Bundle the local UI into one cacheable, offline-capable HTML response."""

import gzip
from base64 import b64encode
from hashlib import sha256
from importlib.resources import files


def _resource(name: str) -> str:
    return files("mediagent.server").joinpath("ui", name).read_text(encoding="utf-8")


def _encoded(name: str) -> str:
    content = files("mediagent.server").joinpath("ui", name).read_bytes()
    return b64encode(content).decode("ascii")


_SCRIPT = "\n".join(
    _resource(f"{part}.js")
    for part in (
        "workspace", "components", "pickers", "playback", "motion", "work-browser", "work-actions", "library", "reel",
        "viewer", "rename",
        "zoom-motion", "naming", "activity",
    )
)
_STYLES = "\n".join(
    _resource(f"{part}.css")
    for part in ("workspace", "components", "pickers", "playback", "motion", "zoom-motion", "works", "preview")
)
SCRIPT_HASH = b64encode(sha256(_SCRIPT.encode()).digest()).decode("ascii")
WEBUI_HTML = (
    _resource("index.html")
    .replace("/* styles */", _STYLES)
    .replace("{{brand}}", _encoded("mark.svg"))
    .replace("{{manrope}}", _encoded("manrope-latin.woff2"))
    .replace("/* scripts */", _SCRIPT)
)

HTML_BYTES = WEBUI_HTML.encode()
HTML_ETAG = '"' + sha256(HTML_BYTES).hexdigest() + '"'
HTML_GZIP = gzip.compress(HTML_BYTES, compresslevel=6, mtime=0)


def render_webui_html() -> str:
    return WEBUI_HTML
