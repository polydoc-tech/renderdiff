"""Render the test fixtures in tests/fixtures/ with a pinned Chrome for Testing build.

Usage: python scripts/render_fixtures.py

Downloads chrome-headless-shell and the Liberation fonts once into a cache directory, checks
both against the SHA-256 below, renders every entry of tests/fixtures/src/fixtures.json and
writes tests/fixtures/provenance.json. Linux x86-64 only, standard library only: Chrome is
driven over the DevTools protocol on a pipe.

An entry in fixtures.json names its HTML source in "src", and "pdf" (a layout below) or
"screenshot" (format, JPEG quality and viewport). "replace" is an [old, new] edit of the HTML,
"css" a style sheet added after the page's own. "launch": "second" renders the entry in a
second browser launch, at least a second after the first, so it differs from its twin in its
dates. An entry with "ghostscript" instead names a fixture rendered by Chrome, which
Ghostscript's pdfwrite, found on PATH, writes again: a second producer, with dates and IDs of
its own. There, "launch": "second" runs Ghostscript at least a second after the first run.

The fonts load from the cache through @font-face, so no font installed on the host can change
a fixture. The tests check how the fixtures relate to each other, such as "the same HTML gives
identical", not their bytes, so a render with another Chrome may change every file and still
pass.
"""

import base64
import datetime
import fcntl
import hashlib
import json
import os
import select
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "renderdiff-fixtures"

CHROME_VERSION = "159.0.8154.112"
CHROME_URL = (
    "https://storage.googleapis.com/chrome-for-testing-public/"
    f"{CHROME_VERSION}/linux64/chrome-headless-shell-linux64.zip"
)
# Chrome for Testing publishes no checksums, so this is the hash of the archive as first
# downloaded on 2026-12-19.
CHROME_SHA256 = "698e182d4e1144476a76e1453057a7cd8b4a5532270ff8813942df620b02a802"

FONTS_VERSION = "2.1.5"
FONTS_URL = (
    "https://github.com/liberationfonts/liberation-fonts/files/7261482/"
    f"liberation-fonts-ttf-{FONTS_VERSION}.tar.gz"
)
FONTS_SHA256 = "7191c669bf38899f73a2094ed00f7b800553364f90e2637010a69c0e268f25d0"
FONT_FACES = {
    ("Liberation Sans", "normal"): "LiberationSans-Regular.ttf",
    ("Liberation Sans", "bold"): "LiberationSans-Bold.ttf",
    ("Liberation Serif", "normal"): "LiberationSerif-Regular.ttf",
    ("Liberation Serif", "bold"): "LiberationSerif-Bold.ttf",
    ("Liberation Mono", "normal"): "LiberationMono-Regular.ttf",
}

# Inches, as the DevTools protocol takes them: A4 with 20 mm margins.
A4 = {"paperWidth": 210 / 25.4, "paperHeight": 297 / 25.4}
MARGINS = {f"margin{side}": 20 / 25.4 for side in ("Top", "Right", "Bottom", "Left")}
LAYOUTS = {
    "doc": {**A4, **MARGINS, "generateTaggedPDF": True, "generateDocumentOutline": True},
    "pages": {**A4, **MARGINS, "generateTaggedPDF": True, "generateDocumentOutline": False},
}
CDP_TIMEOUT_SECONDS = 60
# The PDF dates have a resolution of one second.
SECOND_LAUNCH_DELAY_SECONDS = 1.5


def fetch(url: str, sha256: str, name: str) -> Path:
    """The cached download of url, fetched first if missing; refused unless its hash matches."""
    path = CACHE / name
    if not path.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".partial")
        # The URL is one of the https constants above.
        with urllib.request.urlopen(url, timeout=300) as r, partial.open("wb") as f:  # noqa: S310
            while chunk := r.read(1 << 20):
                f.write(chunk)
        partial.rename(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != sha256:
        path.unlink()
        raise SystemExit(f"{url}: sha256 {digest}, expected {sha256}; the download was deleted")
    return path


def chrome() -> Path:
    archive = fetch(CHROME_URL, CHROME_SHA256, f"chrome-headless-shell-{CHROME_VERSION}.zip")
    root = CACHE / f"chrome-headless-shell-{CHROME_VERSION}"
    exe = root / "chrome-headless-shell-linux64" / "chrome-headless-shell"
    if not exe.exists():
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                z.extract(info, root)
                # zipfile drops the mode bits, and Chrome needs its executables executable.
                if mode := (info.external_attr >> 16) & 0o777:
                    (root / info.filename).chmod(mode)
    return exe


def font_css() -> str:
    archive = fetch(FONTS_URL, FONTS_SHA256, f"liberation-fonts-ttf-{FONTS_VERSION}.tar.gz")
    rules = []
    with tarfile.open(archive) as tar:
        for (family, weight), file in FONT_FACES.items():
            member = tar.extractfile(f"liberation-fonts-ttf-{FONTS_VERSION}/{file}")
            if member is None:
                raise SystemExit(f"{file} is not in {archive}")
            data = base64.b64encode(member.read()).decode()
            rules.append(
                f"@font-face {{ font-family: '{family}'; font-weight: {weight}; "
                f"src: url(data:font/ttf;base64,{data}) format('truetype'); }}"
            )
    return "\n".join(rules)


class Browser:
    """chrome-headless-shell, driven over --remote-debugging-pipe.

    Chrome reads commands on its file descriptor 3 and writes replies and events on 4, each
    message a JSON object ended by a NUL byte."""

    def __init__(self, exe: Path, profile: Path) -> None:
        to_chrome_r, self.to_chrome = os.pipe()
        self.from_chrome, from_chrome_w = os.pipe()

        def wire() -> None:
            # Through numbers above 4 first, so neither dup2 overwrites the other's source.
            r = fcntl.fcntl(to_chrome_r, fcntl.F_DUPFD, 10)
            w = fcntl.fcntl(from_chrome_w, fcntl.F_DUPFD, 10)
            os.dup2(r, 3)
            os.dup2(w, 4)

        # --no-sandbox: Ubuntu's AppArmor blocks the user namespaces Chrome's sandbox needs for
        # a binary it has no profile for, and the pages are this repository's own HTML.
        args = [
            str(exe),
            "--remote-debugging-pipe",
            f"--user-data-dir={profile}",
            "--no-sandbox",
            "--no-first-run",
            "--hide-scrollbars",
        ]
        # A fixed program with fixed flags. preexec_fn is safe here: the script runs no threads.
        self.proc = subprocess.Popen(  # noqa: S603
            args,
            pass_fds=(3, 4),
            preexec_fn=wire,  # noqa: PLW1509
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        os.close(to_chrome_r)
        os.close(from_chrome_w)
        self.buffer = b""
        self.events: list[dict[str, Any]] = []
        self.next_id = 0

    def read(self) -> dict[str, Any]:
        while b"\0" not in self.buffer:
            ready, _, _ = select.select([self.from_chrome], [], [], CDP_TIMEOUT_SECONDS)
            if not ready:
                raise SystemExit(f"Chrome sent nothing for {CDP_TIMEOUT_SECONDS} s")
            chunk = os.read(self.from_chrome, 1 << 16)
            if not chunk:
                raise SystemExit("Chrome closed the pipe")
            self.buffer += chunk
        message, self.buffer = self.buffer.split(b"\0", 1)
        parsed: dict[str, Any] = json.loads(message)
        return parsed

    def call(self, method: str, session: str | None = None, **params: Any) -> dict[str, Any]:
        self.next_id += 1
        command: dict[str, Any] = {"id": self.next_id, "method": method, "params": params}
        if session:
            command["sessionId"] = session
        os.write(self.to_chrome, json.dumps(command).encode() + b"\0")
        while True:
            message = self.read()
            if message.get("id") != self.next_id:
                self.events.append(message)
                continue
            if "error" in message:
                raise SystemExit(f"{method}: {message['error']}")
            result: dict[str, Any] = message["result"]
            return result

    def wait_for(self, method: str, session: str) -> None:
        while True:
            for n, event in enumerate(self.events):
                if event.get("method") == method and event.get("sessionId") == session:
                    del self.events[: n + 1]
                    return
            self.events.append(self.read())

    def close(self) -> None:
        self.call("Browser.close")
        self.proc.wait(timeout=CDP_TIMEOUT_SECONDS)
        os.close(self.to_chrome)
        os.close(self.from_chrome)


def html_for(spec: dict[str, Any], fonts: str) -> str:
    html: str = (FIXTURES / "src" / spec["src"]).read_text(encoding="utf-8")
    if "replace" in spec:
        old, new = spec["replace"]
        if old not in html:
            raise SystemExit(f"{spec['src']} does not contain {old!r}")
        html = html.replace(old, new)
    styles = f"<style>\n{fonts}\n</style>\n"
    if "css" in spec:
        styles += f"<style>{spec['css']}</style>\n"
    return html.replace("</head>", styles + "</head>", 1)


def render(browser: Browser, spec: dict[str, Any], fonts: str, workdir: Path) -> bytes:
    page = workdir / "page.html"
    page.write_text(html_for(spec, fonts), encoding="utf-8")
    target = browser.call("Target.createTarget", url="about:blank")["targetId"]
    session = browser.call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
    browser.call("Page.enable", session)
    if "screenshot" in spec:
        viewport = spec["screenshot"]["viewport"]
        browser.call(
            "Emulation.setDeviceMetricsOverride",
            session,
            width=viewport["width"],
            height=viewport["height"],
            deviceScaleFactor=1,
            mobile=False,
        )
    browser.call("Page.navigate", session, url=page.as_uri())
    browser.wait_for("Page.loadEventFired", session)
    failed = browser.call(
        "Runtime.evaluate",
        session,
        expression="document.fonts.ready.then(() =>"
        " [...document.fonts].filter(f => f.status === 'error').map(f => f.family))",
        awaitPromise=True,
        returnByValue=True,
    )["result"]["value"]
    if failed:
        raise SystemExit(f"{spec['src']}: fonts failed to load: {failed}")
    if "screenshot" in spec:
        shot = spec["screenshot"]
        params: dict[str, Any] = {"format": shot["type"]}
        if "quality" in shot:
            params["quality"] = shot["quality"]
        data = browser.call("Page.captureScreenshot", session, **params)["data"]
    else:
        data = browser.call(
            "Page.printToPDF", session, printBackground=True, **LAYOUTS[spec["pdf"]]
        )["data"]
    browser.call("Target.closeTarget", targetId=target)
    return base64.b64decode(data)


def launches(specs: dict[str, dict[str, Any]]) -> list[dict[str, dict[str, Any]]]:
    """specs split into the first run and the "launch": "second" one."""
    return [
        {name: spec for name, spec in specs.items() if spec.get("launch") != "second"},
        {name: spec for name, spec in specs.items() if spec.get("launch") == "second"},
    ]


def ghostscript() -> tuple[str, str]:
    """The gs on PATH and its version."""
    gs = shutil.which("gs")
    if gs is None:
        raise SystemExit("Ghostscript's gs is not on PATH; the ghostscript entries need it")
    done = subprocess.run([gs, "--version"], capture_output=True, text=True, check=True)  # noqa: S603
    return gs, done.stdout.strip()


def main() -> None:
    specs: dict[str, dict[str, Any]] = json.loads(
        (FIXTURES / "src" / "fixtures.json").read_text(encoding="utf-8")
    )
    exe, fonts = chrome(), font_css()
    gs, gs_version = ghostscript()
    rendered = {name: spec for name, spec in specs.items() if "ghostscript" not in spec}
    for n, batch in enumerate(launches(rendered)):
        if n:
            time.sleep(SECOND_LAUNCH_DELAY_SECONDS)
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            (workdir / "profile").mkdir()
            browser = Browser(exe, workdir / "profile")
            try:
                for name, spec in batch.items():
                    (FIXTURES / name).write_bytes(render(browser, spec, fonts, workdir))
                    print(f"rendered {name}")
            finally:
                browser.close()
    for n, batch in enumerate(launches({k: v for k, v in specs.items() if k not in rendered})):
        if n:
            time.sleep(SECOND_LAUNCH_DELAY_SECONDS)
        for name, spec in batch.items():
            source, target = FIXTURES / spec["ghostscript"], FIXTURES / name
            command = [gs, "-q", "-dSAFER", "-sDEVICE=pdfwrite", "-o", str(target), str(source)]
            subprocess.run(command, check=True)  # noqa: S603
            print(f"wrote {name} with Ghostscript")
    provenance = {
        "renderer": f"chrome-headless-shell {CHROME_VERSION}",
        "renderer_url": CHROME_URL,
        "second_producer": f"Ghostscript {gs_version}, pdfwrite, for the entries with ghostscript",
        "fonts": f"Liberation {FONTS_VERSION}, SIL Open Font License 1.1",
        "fonts_url": FONTS_URL,
        "script": "scripts/render_fixtures.py",
        "rendered": datetime.datetime.now(datetime.UTC).date().isoformat(),
    }
    (FIXTURES / "provenance.json").write_text(
        json.dumps(provenance, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
