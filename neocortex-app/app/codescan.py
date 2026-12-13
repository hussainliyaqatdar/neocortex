"""Find the tracking calls in application code, to explain what each product event means.

Plain text search, so the same code always gives the same result. A model, when one is allowed, only describes
what was found. Code is read in memory: never written to disk, imported or run."""
from __future__ import annotations

import io
import re
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

from .redact import redactor

EXTENSIONS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".vue", ".svelte", ".html", ".py", ".rb", ".go", ".java", ".kt",
              ".swift", ".dart", ".php", ".cs", ".m"}
SKIP_DIRS = {"node_modules", "vendor", "dist", "build", "out", "coverage", ".git", ".next", "target", "venv", ".venv",
             "__pycache__", "__tests__", "__mocks__", "test", "tests", "spec", "pods"}
MAX_FILE_BYTES = 500_000
MAX_TOTAL_BYTES = 60_000_000
MAX_FILES = 8000
MAX_REFS = 3                # places kept per event
CONTEXT = 8                 # lines kept each side of a call


@dataclass
class Ref:
    file: str
    line: int
    snippet: str
    component: str = ""
    trigger: str = "code path"
    properties: list[str] = field(default_factory=list)

    def public(self) -> dict:
        return {"file": self.file, "line": self.line, "snippet": self.snippet, "component": self.component,
                "trigger": self.trigger, "properties": self.properties}


# track("x"), mixpanel.track('x'), logEvent("x"), posthog.capture(`x`), trackEvent(EVENTS.X)
_CALL = re.compile(
    r"""(?<![\w$])(?:(?:[\w$]+\.)*)(?:track|trackEvent|track_event|logEvent|log_event|capture)\s*\(\s*
        (?:\{\s*)?(?:(?:event|name|event_name|eventName)\s*[:=]\s*)?
        (?:(?P<q>['"`])(?P<lit>[^'"`\n]{1,80})(?P=q)|(?P<ref>[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+|[A-Z][A-Z0-9_]{2,}))""",
    re.X)
_GTAG = re.compile(r"""(?<![\w$])gtag\s*\(\s*['"]event['"]\s*,\s*(?P<q>['"])(?P<lit>[^'"\n]{1,80})(?P=q)""")
_CONSTANT = re.compile(r"""(?<![\w$])(?P<key>[A-Z][A-Z0-9_]{2,})\s*[:=]\s*(?P<q>['"`])(?P<val>[^'"`\n]{1,80})(?P=q)""")
_DEFINITION = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:public\s+|private\s+|override\s+)?"
    r"(?:(?:async\s+)?function\s+(\w+)|class\s+(\w+)|def\s+(\w+)|func\s+(\w+)|fun\s+(\w+)|"
    r"(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>|(?:const|let|var)\s+([A-Z]\w+)\s*=)")
_SECRET = re.compile(
    r"""(?ix)((?:api[_-]?key|secret|token|passw(?:or)?d|authorization|client[_-]?secret|private[_-]?key)["']?\s*[:=]\s*)
        (["'`])[^"'`\n]{6,}\2""")
_TOKENISH = re.compile(r"\b(?:sk|pk|rk|ghp|gho|github_pat|xox[abp]|AKIA|AIza)[A-Za-z0-9_\-]{12,}\b|\b[A-Fa-f0-9]{32,}\b|eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]+")


def scrub(text: str) -> str:
    """Remove likely credentials and personal data from a snippet before it is stored or shown to a model."""
    text = _SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}[removed]{m.group(2)}", text)
    return redactor.text(_TOKENISH.sub("[removed]", text))


def _wanted(path: str) -> bool:
    parts = [p.lower() for p in path.split("/")]
    name = parts[-1]
    return (Path(name).suffix in EXTENSIONS and not any(p in SKIP_DIRS for p in parts[:-1])
            and not name.endswith((".min.js", ".d.ts")) and ".test." not in name and ".spec." not in name)


def files_from_archive(data: bytes) -> dict[str, str]:
    """{path: text} for the source files of a gzipped tarball. Nothing is extracted to disk, and only regular
    files are read, so a link or a ../ path in the archive has no effect."""
    out: dict[str, str] = {}
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            for m in tar:
                if not m.isfile() or m.size > MAX_FILE_BYTES:
                    continue
                path = m.name.split("/", 1)[-1]            # GitHub puts everything in one top folder
                if not _wanted(path):
                    continue
                total += m.size
                if total > MAX_TOTAL_BYTES or len(out) >= MAX_FILES:
                    break
                f = tar.extractfile(m)
                if f:
                    out[path] = f.read().decode("utf-8", "replace")
    except (tarfile.TarError, EOFError, OSError) as e:
        raise ValueError("The download was not a readable code archive.") from e
    return out


def files_from_folder(root: Path) -> dict[str, str]:
    out = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_file() and _wanted(rel) and p.stat().st_size <= MAX_FILE_BYTES:
            out[rel] = p.read_text(encoding="utf-8", errors="replace")
    return out


def _component(lines: list[str], i: int) -> str:
    """The nearest named function or class above the call, preferring a capitalised one (a screen or component)."""
    first = ""
    for j in range(i, max(-1, i - 80), -1):
        m = _DEFINITION.match(lines[j])
        if m:
            name = next(g for g in m.groups() if g)
            if name[0].isupper():
                return name
            first = first or name
    return first


def _trigger(lines: list[str], i: int) -> str:
    """How the call is reached, judged from the closest lines above it (the call's own line first)."""
    signs = (("error", r"\bcatch\b|\.catch\(|\bexcept\b|onError"),
             ("click", r"onClick|onPress|onTap|addEventListener\(\s*['\"]click|@click|\w+Click\b|setOnClickListener"),
             ("form submit", r"onSubmit|handleSubmit|@submit|addEventListener\(\s*['\"]submit|\bonSubmit\w*"),
             ("page or screen view", r"useEffect\(|componentDidMount|viewDidAppear|onResume|mounted\(\)|DOMContentLoaded"))
    for j in range(i, max(-1, i - 7), -1):
        for label, pattern in signs:
            if re.search(pattern, lines[j]):
                return label
        if j < i and _DEFINITION.match(lines[j]):
            break
    return "code path"


def _properties(text: str) -> list[str]:
    """Keys of the object passed after the event name."""
    m = re.match(r"\s*,\s*\{(.*?)\}", text, re.S)
    if not m:
        return []
    body = re.sub(r"\{[^{}]*\}|\([^()]*\)", "", m.group(1))
    keys = []
    for part in body.split(","):
        k = re.match(r"\s*['\"]?([A-Za-z_]\w*)['\"]?\s*(?::|$)", part)
        if k and k.group(1) not in keys:
            keys.append(k.group(1))
    return keys[:20]


def _ref(path: str, lines: list[str], i: int, after: str) -> Ref:
    lo, hi = max(0, i - CONTEXT), min(len(lines), i + CONTEXT // 2 + 1)
    return Ref(path, i + 1, scrub("\n".join(line[:200] for line in lines[lo:hi])), _component(lines, i),
               _trigger(lines, i), _properties(after))


def find_events(files: dict[str, str], known: set[str] | None = None) -> dict[str, list[Ref]]:
    """{event name: where it is fired}. `known` are the event names seen in the warehouse: a quoted string equal
    to one of them counts too, which covers teams with their own wrapper around the tracking library."""
    constants: dict[str, set[str]] = {}
    for text in files.values():
        for m in _CONSTANT.finditer(text):
            constants.setdefault(m.group("key"), set()).add(m.group("val"))

    found: dict[str, list[Ref]] = {}
    seen: set[tuple[str, str, int]] = set()

    def add(name: str, path: str, lines: list[str], i: int, after: str) -> None:
        if (name, path, i) in seen or len(found.get(name, [])) >= MAX_REFS:
            return
        seen.add((name, path, i))
        found.setdefault(name, []).append(_ref(path, lines, i, after))

    for path, text in sorted(files.items()):
        lines = text.splitlines()
        for pattern in (_CALL, _GTAG):
            for m in pattern.finditer(text):
                name = m.group("lit")
                if not name:
                    values = constants.get(m.group("ref").split(".")[-1], set())
                    if len(values) != 1:              # an unknown or ambiguous constant is not guessed
                        continue
                    name = next(iter(values))
                if "${" in name:
                    continue
                add(name, path, lines, text.count("\n", 0, m.start()), text[m.end():m.end() + 400])

    missing = {n for n in (known or set()) if n not in found and len(n) >= 4}
    if missing:
        quoted = re.compile("(['\"`])(" + "|".join(re.escape(n) for n in sorted(missing, key=len, reverse=True)) + r")\1")
        for path, text in sorted(files.items()):
            lines = text.splitlines()
            for m in quoted.finditer(text):
                if _CONSTANT.search(lines[text.count("\n", 0, m.start())]):
                    continue                          # the constant's own definition is not a firing
                add(m.group(2), path, lines, text.count("\n", 0, m.start()), text[m.end():m.end() + 400])
    return found
