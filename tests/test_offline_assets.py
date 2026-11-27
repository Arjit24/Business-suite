"""Works offline: no template or static file may load anything from the internet."""

import re

import pytest

from suite.settings.base import BASE_DIR

# Things that make a browser fetch a URL. Plain mentions (comments, SVG
# xmlns="http://www.w3.org/2000/svg" inside data: URIs) are fine.
REMOTE = r"(?:https?:)?//[^/\s\"'<>]"
PATTERNS = {
    ".html": [
        re.compile(rf"""\b(?:src|href|action|poster|data)\s*=\s*["']?{REMOTE}""", re.I),
        re.compile(rf"""url\(\s*["']?{REMOTE}""", re.I),
    ],
    ".css": [
        re.compile(rf"""url\(\s*["']?{REMOTE}""", re.I),
        re.compile(rf"""@import\s+(?:url\()?\s*["']?{REMOTE}""", re.I),
    ],
    ".js": [re.compile(r"""["'`]https?://""", re.I)],
}
SKIP_DIRS = {".venv", "node_modules", "staticfiles", ".git"}


def asset_files():
    for folder in ("templates", "static", "core", "contacts", "modules"):
        for path in sorted((BASE_DIR / folder).rglob("*")):
            if path.suffix in PATTERNS and not SKIP_DIRS & set(path.parts):
                yield path


def test_asset_files_found():
    names = {p.name for p in asset_files()}
    assert {"base.html", "htmx.min.js", "suite.css", "suite.js"} <= names


@pytest.mark.parametrize("path", list(asset_files()), ids=lambda p: str(p.relative_to(BASE_DIR)))
def test_no_remote_assets(path):
    text = path.read_text(encoding="utf-8")
    for pattern in PATTERNS[path.suffix]:
        match = pattern.search(text)
        assert match is None, f"{path.name} loads a remote URL: {match.group(0)!r}"


@pytest.mark.parametrize(
    ("suffix", "text"),
    [
        (".html", '<script src="https://cdn.example.com/x.js"></script>'),
        (".html", "<link href='//cdn.example.com/x.css'>"),
        (".css", "@import url(https://fonts.example.com/x.css);"),
        (".css", "body { background: url('http://example.com/a.png') }"),
        (".js", 'fetch("https://example.com/track")'),
    ],
)
def test_patterns_catch_remote_urls(suffix, text):
    assert any(p.search(text) for p in PATTERNS[suffix])


def test_patterns_allow_svg_namespaces():
    css = """a{background:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg'%3E")}"""
    assert not any(p.search(css) for p in PATTERNS[".css"])


def test_vendored_files_match_recorded_checksums():
    import hashlib

    readme = (BASE_DIR / "static/vendor/README.md").read_text()
    rows = re.findall(r"`(\w+/[\w.-]+\.(?:js|css|svg|woff2))`.*`([0-9a-f]{64})`", readme)
    assert len(rows) == 6
    for name, digest in rows:
        data = (BASE_DIR / "static/vendor" / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == digest, name
