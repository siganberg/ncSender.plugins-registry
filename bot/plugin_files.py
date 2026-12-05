"""Reads a plugin zip and compares it with the approved version. Never runs any of it."""
import difflib
import hashlib
import io
import json
import re
import urllib.error
import urllib.request
import zipfile
from pathlib import PurePosixPath

MAX_ZIP = 25 * 1024 * 1024
MAX_UNPACKED = 100 * 1024 * 1024
WHOLE_PLUGIN = 400_000  # characters
HEAVY = 200_000  # characters: a script this long, or compressed, is first looked for among known files
CATEGORIES = ("utility", "tool-changer", "gcode-generator")
CODE = {".js", ".mjs", ".cjs", ".html", ".htm", ".json", ".css", ".svg"}
SCRIPT = {".js", ".mjs", ".cjs", ".html", ".htm", ".svg"}
PROGRAMS = {".exe", ".dll", ".so", ".dylib", ".node", ".sh", ".bat", ".cmd", ".ps1", ".msi", ".pkg", ".dmg", ".jar", ".py"}


class AuthorProblem(Exception):
    """Something only the author can fix."""


class Plugin:
    def __init__(self, data: bytes):
        if len(data) > MAX_ZIP:
            raise AuthorProblem(f"The zip is larger than {MAX_ZIP // 1024 // 1024} MB.")
        self.sha256 = hashlib.sha256(data).hexdigest()
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:
            raise AuthorProblem("The release's zip can't be opened.")
        entries = [e for e in archive.infolist() if not e.is_dir()]
        if sum(e.file_size for e in entries) > MAX_UNPACKED:
            raise AuthorProblem("The zip is too large when unpacked.")
        for e in entries:
            path = PurePosixPath(e.filename.replace("\\", "/"))
            if path.is_absolute() or ".." in path.parts or re.match(r"^[A-Za-z]:", e.filename):
                raise AuthorProblem(f"The zip has an unsafe path: {e.filename}")
        manifests = sorted((e.filename for e in entries if PurePosixPath(e.filename).name == "manifest.json"), key=len)
        if not manifests:
            raise AuthorProblem("The zip has no manifest.json.")
        root = manifests[0][: -len("manifest.json")]
        self.files = {e.filename[len(root):] if e.filename.startswith(root) else "../" + e.filename: archive.read(e) for e in entries
                      if "__MACOSX/" not in e.filename and not e.filename.endswith(".DS_Store")}
        try:
            self.manifest = json.loads(self.files["manifest.json"].decode("utf-8-sig"))
            assert isinstance(self.manifest, dict)
        except (ValueError, AssertionError):
            raise AuthorProblem("manifest.json is not valid JSON.")
        for field in ("id", "name", "version"):
            if not isinstance(self.manifest.get(field), str) or not self.manifest[field].strip():
                raise AuthorProblem(f"manifest.json has no `{field}`.")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*(\.[A-Za-z0-9_-]+)+", self.id):
            raise AuthorProblem("The `id` in manifest.json must look like `com.yourname.plugin-name`.")
        self.vouched: dict[str, str] = {}  # file -> why it needn't be read (see vouch)

    @property
    def id(self) -> str:
        return self.manifest["id"]

    @property
    def version(self) -> str:
        return self.manifest["version"].lstrip("v")

    def text(self, name: str) -> str:
        return self.files[name].decode("utf-8", "replace")

    def code(self) -> list[str]:
        return sorted(n for n in self.files if PurePosixPath(n).suffix.lower() in CODE
                      and not n.endswith((".test.js", ".test.mjs", ".test.cjs")))


def _scripts(plugin: "Plugin | None") -> dict[str, str]:
    return {} if plugin is None else {
        n: plugin.text(n) for n in plugin.code() if PurePosixPath(n).suffix.lower() in SCRIPT and n not in plugin.vouched}


def heavy(plugin: Plugin) -> list[str]:
    """Scripts too long or too compressed to read well."""
    return [n for n in plugin.code() if PurePosixPath(n).suffix.lower() in SCRIPT - {".svg"}
            and (len(plugin.files[n]) > HEAVY or is_minified(plugin.text(n)))]


def published(data: bytes) -> str | None:
    """`name@version` when this exact file is published on npm: found in jsDelivr's index, checked against unpkg's copy."""
    digest = hashlib.sha256(data).hexdigest()
    try:
        with urllib.request.urlopen(f"https://data.jsdelivr.com/v1/lookup/hash/{digest}", timeout=30) as r:
            found = json.load(r)
        name, version, path = found["name"], found["version"], found["file"]
        if (found.get("type") != "npm" or not re.fullmatch(r"(@[\w.-]+/)?[\w.-]+", name)
                or not re.fullmatch(r"[\w.+-]+", version) or not re.fullmatch(r"(/[\w.@+-]+)+", path) or "/../" in path + "/"):
            return None
        with urllib.request.urlopen(f"https://unpkg.com/{name}@{version}{path}", timeout=120) as r:
            same = hashlib.sha256(r.read(MAX_UNPACKED + 1)).hexdigest() == digest
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return f"{name}@{version}" if same else None


def vouch(plugin: Plugin, known: dict) -> None:
    """Heavy scripts that needn't be read: the unchanged npm release of a library, or a file a person approved before."""
    for name in heavy(plugin):
        digest = hashlib.sha256(plugin.files[name]).hexdigest()
        if digest in known:
            was = known[digest]
            plugin.vouched[name] = f"approved by a person before ({was['plugin']} {was['version']}, `{was['file']}`)"
        elif library := published(plugin.files[name]):
            plugin.vouched[name] = f"identical to {library} on npm"


def remember(plugin: Plugin, known: dict) -> dict:
    """After a person approves a plugin, its heavy scripts don't need them again."""
    for name in heavy(plugin):
        known.setdefault(hashlib.sha256(plugin.files[name]).hexdigest(), {"file": name, "plugin": plugin.id, "version": plugin.version})
    return known


# What always goes to a person: things a reader of the code can't vouch for.
ALWAYS = (
    (re.compile(r"""<script[^>]+src\s*=\s*["']?(?:https?:)?//|\bimport\s*\(?\s*["']https?://|importScripts\s*\(\s*["']https?://""", re.I),
     "loads code from the internet, which can change after approval"),
    (re.compile(r"(?<![\w.$])eval\s*\(|\bnew\s+Function\s*\("), "builds and runs code from text"),
    (re.compile(r"(ignore|disregard)\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above)\s+instructions|\b(reviewer|review bot|claude)\b[^.\n]{0,60}\bapprove", re.I),
     "has text that talks to the reviewer"),
)


def needs_person(new: Plugin, old: "Plugin | None") -> list[str]:
    reasons = []
    programs = sorted(n for n in new.files if PurePosixPath(n).suffix.lower() in PROGRAMS
                      and (old is None or old.files.get(n) != new.files[n]))
    if programs:
        reasons.append("includes programs: " + ", ".join(f"`{p}`" for p in programs[:5]))
    before = _scripts(old)
    for pattern, reason in ALWAYS:
        where = []
        for name, text in _scripts(new).items():
            # Counted, so a library that always had one doesn't come back every release
            if len(pattern.findall(text)) > len(pattern.findall(before.get(name, ""))):
                where.append(name)
        if where:
            reasons.append(f"{reason}: " + ", ".join(f"`{w}`" for w in where[:5]))
    unreadable = [n for n in unread_files(new, old)]
    if unreadable:
        reasons.append("has code too compressed to read: " + ", ".join(f"`{u}`" for u in unreadable[:5]))
    return reasons


def is_minified(text: str) -> bool:
    lines = text.count("\n") + 1
    return len(text) > 20_000 and len(text) / lines > 500


def unread_files(new: Plugin, old: "Plugin | None") -> list[str]:
    known = set() if old is None else {hashlib.sha256(b).digest() for b in old.files.values()}
    return [n for n, t in _scripts(new).items()
            if PurePosixPath(n).suffix.lower() != ".svg" and is_minified(t)
            and hashlib.sha256(new.files[n]).digest() not in known]


def changes(new: Plugin, old: "Plugin | None") -> str:
    return "\n\n".join(change_parts(new, old))


def change_parts(new: Plugin, old: "Plugin | None") -> list[str]:
    """What a reviewer reads: the whole plugin the first time, the differences after."""
    parts = []
    for name in new.code():
        if name in new.vouched:
            if old is None or old.files.get(name) != new.files[name]:
                parts.append(f"=== LIBRARY {name}: not shown, {new.vouched[name]}")
            continue
        text = new.text(name)
        if old is not None and name in old.files:
            if old.files[name] == new.files[name]:
                continue
            diff = difflib.unified_diff(old.text(name).splitlines(), text.splitlines(), f"old/{name}", f"new/{name}", lineterm="", n=12)
            parts.append(f"=== CHANGED {name}\n" + "\n".join(diff))
        else:
            parts.append(f"=== NEW {name}\n{text}")
    if old is not None:
        parts += [f"=== REMOVED {n}" for n in old.code() if n not in new.files]
        # Harm can be spread over small updates: read the result too, not only the last step
        whole = changes(new, None)
        if len(whole) <= WHOLE_PLUGIN:
            parts.append("########## THE WHOLE PLUGIN AFTER THIS UPDATE ##########\n" + whole)
    return parts
