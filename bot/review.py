#!/usr/bin/env python3
"""Decides which plugin releases ncSender offers.

  review.py updates            review new releases of the listed plugins
  review.py submission ISSUE   review a plugin someone submitted
  review.py decided ISSUE      the maintainer put `approved` or `rejected` on an issue
  review.py baseline           approve what is live now (once, when the bot starts)

approved.json is the result: the store and the apps offer only what it lists.
A release that isn't approved changes nothing for users; they keep the one before.
"""
import datetime
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

from plugin_files import CATEGORIES, AuthorProblem, MAX_ZIP, Plugin, change_parts, needs_person, remember, vouch

ROOT = Path(os.environ.get("REGISTRY_ROOT") or Path(__file__).resolve().parent.parent)
REPO = os.environ.get("GITHUB_REPOSITORY", "siganberg/ncSender.plugins-registry")
MAINTAINER = "siganberg"
TOKEN = os.environ.get("GITHUB_TOKEN", "")
MARKER = re.compile(r"<!-- ncsender-review (\{.*?\}) -->")
TRUSTED_OWNERS = {"siganberg"}


# ---- GitHub -----------------------------------------------------------------

def github(path: str, method: str = "GET", body: dict | None = None):
    request = urllib.request.Request(
        f"https://api.github.com/{path}", method=method, data=None if body is None else json.dumps(body).encode(),
        headers={"Accept": "application/vnd.github+json", "User-Agent": "ncSender-registry",
                 **({"Authorization": f"Bearer {TOKEN}"} if TOKEN else {})})
    with urllib.request.urlopen(request, timeout=60) as response:
        data = response.read()
    return json.loads(data) if data else None


def download(url: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ncSender-registry"}), timeout=120) as r:
        data = r.read(MAX_ZIP + 1)
    return data


def comment(issue: int, text: str, labels: list[str] = (), close: bool = False):
    github(f"repos/{REPO}/issues/{issue}/comments", "POST", {"body": text})
    if labels:
        github(f"repos/{REPO}/issues/{issue}/labels", "POST", {"labels": list(labels)})
    if close:
        github(f"repos/{REPO}/issues/{issue}", "PATCH", {"state": "closed"})


def unlabel(issue: int, *labels: str):
    for label in labels:
        try:
            github(f"repos/{REPO}/issues/{issue}/labels/{label}", "DELETE")
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise


def plain(text: str) -> str:
    """An author's text in an issue: no mentions, links, hidden markers or layout."""
    return re.sub(r"\s+", " ", text.replace("<", "‹").replace("@", "@​").replace("`", "'")).strip()[:600]


# ---- files ------------------------------------------------------------------

def load(name: str, default):
    path = ROOT / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def save(name: str, data):
    (ROOT / name).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def version_key(version: str):
    core, _, pre = version.lstrip("v").partition("-")
    numbers = tuple(int(n) for n in re.findall(r"\d+", core)[:4])
    return numbers, pre == "", [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"[.-]", pre)]


def repo_path(url: str) -> str | None:
    m = re.match(r"^https://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?(?:[/?#].*)?$", (url or "").strip())
    return f"{m[1]}/{m[2]}" if m else None


# ---- releases ---------------------------------------------------------------

def newest(repo: str) -> dict[str, dict]:
    """The newest stable release, and the newest of any kind when that is a beta."""
    found = []
    for r in github(f"repos/{repo}/releases?per_page=30"):
        asset = next((a for a in r["assets"] if a["name"].lower().endswith(".zip")), None)
        if not r["draft"] and asset:
            found.append({"version": r["tag_name"].lstrip("v"), "tag": r["tag_name"], "beta": r["prerelease"],
                          "url": asset["browser_download_url"], "assetId": asset["id"], "notes": r["body"] or "",
                          "page": r["html_url"]})
    found.sort(key=lambda r: version_key(r["version"]), reverse=True)
    out = {}
    if stable := next((r for r in found if not r["beta"]), None):
        out["stable"] = stable
    if found and found[0]["beta"]:
        out["beta"] = found[0]
    return out


def file_list(plugin: Plugin) -> str:
    """Every file in the release, so the reviewer never takes one it isn't shown for missing."""
    lines = [f"- {n} ({len(plugin.files[n]):,} bytes)" for n in sorted(plugin.files)]
    return ("=== FILES IN THE RELEASE (all of them are present; pictures and other non-text files"
            " are not shown, and a long file may be shown in pieces across several reviews)\n" + "\n".join(lines))


def pieces(part: str, room: int) -> list[str]:
    """A file's text in pieces of at most `room` characters, split between lines, each labelled."""
    if len(part) <= room:
        return [part]
    head, _, body = part.partition("\n")
    chunks, cur = [], ""
    for line in body.splitlines(keepends=True):
        while len(line) > room - 200:  # a single very long line
            if cur:
                chunks.append(cur); cur = ""
            chunks.append(line[:room - 200]); line = line[room - 200:]
        if len(cur) + len(line) > room - 200:
            chunks.append(cur); cur = ""
        cur += line
    if cur:
        chunks.append(cur)
    return [f"{head} (piece {i} of {len(chunks)})\n{c}" for i, c in enumerate(chunks, 1)]


def review(repo: str, release: dict, approved: dict | None) -> tuple[str, Plugin, str, list[str]]:
    """(approve | person, plugin, summary, reasons). Raises AuthorProblem."""
    new = Plugin(download(release["url"]))
    if version_key(new.version) != version_key(release["version"]):
        raise AuthorProblem(f"The release is {release['version']}, but its manifest.json says {new.version}.")
    # ncSender looks for updates where the manifest says. Elsewhere, they would skip this review.
    source = repo_path(new.manifest.get("repository") or "")
    if not source or source.split("/")[0].lower() != repo.split("/")[0].lower():
        raise AuthorProblem(f"`repository` in manifest.json must be https://github.com/{repo}")
    if repo.split("/")[0] in TRUSTED_OWNERS:
        return "approve", new, "ncSender's own plugin.", []

    old = None
    if approved:
        try:
            data = download(approved["url"])
            candidate = Plugin(data)
            old = candidate if candidate.sha256 == approved["sha256"] else None
        except (AuthorProblem, urllib.error.URLError):
            pass  # The approved file is gone: read the whole plugin again
    vouch(new, load("known-files.json", {}))
    reasons = needs_person(new, old)
    if old:
        added = set(new.manifest.get("permissions") or []) - set(old.manifest.get("permissions") or [])
        if added:
            reasons.append("asks for new permissions: " + ", ".join(sorted(map(str, added))))

    import judge
    # Too long for one reading: read in parts. Files are kept whole when they
    # fit; a file longer than one reading is read in pieces, so nothing is left out.
    room = judge.MAX_CHARS - len(file_list(new)) - 2000
    batches = []
    for part in change_parts(new, old):
        if len(part) > room and part.startswith("#####"):
            continue  # The whole plugin after an update is extra; the changes are what count
        for piece in pieces(part, room):
            if batches and len(batches[-1]) + len(piece) + 2 <= room:
                batches[-1] += "\n\n" + piece
            else:
                batches.append(piece)
    summaries, skipped = [], [f"Not read: `{n}`, {why}." for n, why in sorted(new.vouched.items())
                              if old is None or old.files.get(n) != new.files[n]]
    try:
        for i, text in enumerate(batches or [""], 1):
            part = f" Part {i} of {len(batches)}: the plugin is too long to read at once; judge what this part shows." if len(batches) > 1 else ""
            verdict = judge.ask(judge.prompt(new.manifest["name"], new.version, old and old.version, release["notes"],
                                             file_list(new) + "\n\n" + text, part))
            summaries.append(verdict.summary)
            if verdict.decision == "author" and len(batches) > 1:
                # One part can't see the rest: what looks missing may be in another part
                verdict.decision = "person"
            if verdict.decision == "author":
                raise AuthorProblem(" ".join(verdict.reasons) or verdict.summary)
            reasons += verdict.reasons if verdict.decision == "person" else []
            if verdict.decision == "person" and not verdict.reasons:
                reasons.append("the reviewer wasn't sure")
    except (AuthorProblem, judge.Unavailable):
        raise
    except Exception as error:  # No answer is never a yes
        print(f"::warning::{new.id}: Claude didn't answer: {type(error).__name__}: {error}")
        reasons.append("couldn't be read automatically")
    reasons = list(dict.fromkeys(reasons))
    return ("person" if reasons else "approve"), new, " ".join(s for s in summaries + skipped if s), reasons


def entry(repo: str, plugin: Plugin, tag: str, current: dict | None = None) -> dict:
    """The plugin's card in the Plugin Manager, from its own manifest."""
    m, current = plugin.manifest, current or {}
    category = m.get("category") if m.get("category") in CATEGORIES else current.get("category", "utility")
    icon = m.get("icon")
    platforms = m.get("platforms") if isinstance(m.get("platforms"), dict) and m["platforms"] else current.get("platforms")
    return {**current, "id": plugin.id, "name": m["name"],
            "author": current.get("author") or m.get("author") or repo.split("/")[0],
            "description": current.get("description") or m.get("description") or "", "category": category, "version": plugin.version,
            "iconUrl": current.get("iconUrl") or (f"https://raw.githubusercontent.com/{repo}/{tag}/{icon}" if icon else ""),
            "repository": f"https://github.com/{repo}", "releaseUrl": f"https://github.com/{repo}/releases",
            "minAppVersion": m.get("minAppVersion") or current.get("minAppVersion") or "2.0.0",
            "platforms": platforms or {"pro-v2": m.get("minAppVersion") or "2.0.0"}}


def channels_of(plugin_id: str) -> dict[str, dict]:
    return {k: v for k, v in load("approved.json", {}).get(plugin_id, {}).items() if k in ("stable", "beta")}


def known_authors() -> set[str]:
    approved = load("approved.json", {})
    return {repo_path(p["repository"]).split("/")[0].lower() for p in load("plugins.json", []) if p["id"] in approved} | TRUSTED_OWNERS


def publish(repo: str, channel: str, release: dict, plugin: Plugin, by: str):
    approved = load("approved.json", {})
    approved.setdefault(plugin.id, {}).pop("blocked", None)
    approved[plugin.id][channel] = {
        "version": plugin.version, "sha256": plugin.sha256, "url": release["url"], "tag": release["tag"],
        "assetId": release["assetId"],
        "minAppVersion": plugin.manifest.get("minAppVersion") or "",
        "approvedAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "by": by}
    save("approved.json", dict(sorted(approved.items())))
    plugins = load("plugins.json", [])
    at = next((i for i, p in enumerate(plugins) if p["id"] == plugin.id), None)
    if at is None:
        plugins.append(entry(repo, plugin, release["tag"]))
    elif channel == "stable":
        plugins[at] = {**plugins[at], "version": plugin.version}
    save("plugins.json", plugins)


def hold(plugin_id: str, release: dict, why: str, issue: int | None = None):
    """Remembered, so each release is reviewed once."""
    held = load("held.json", {})
    held[plugin_id] = {**held.get(plugin_id, {}), str(release["assetId"]): {"version": release["version"], "why": why, "issue": issue}}
    save("held.json", dict(sorted(held.items())))


def report(name: str, version: str, release: dict, summary: str, reasons: list[str], old: dict | None) -> str:
    links = f"[Release]({release['page']})"
    if old:
        links += f" · [What changed]({release['page'].split('/releases/')[0]}/compare/{old['tag']}...{release['tag']})"
    return "\n\n".join(filter(None, [
        f"**{plain(name)} {plain(version)}** needs a person to decide.",
        plain(summary),
        "\n".join(f"- {plain(reason)}" for reason in reasons),
        links,
        f"@{MAINTAINER}: add the label `approved` or `rejected`. Until then "
        + (f"users keep version {old['version']}." if old else "users don't see it.")]))


def marker(repo: str, channel: str, release: dict, plugin: Plugin) -> str:
    """What was reviewed, so that exactly this file is published on approval."""
    data = {"repo": repo, "channel": channel, "id": plugin.id, "sha256": plugin.sha256,
            **{k: release[k] for k in ("assetId", "url", "tag", "version")}}
    return f"\n\n<!-- ncsender-review {json.dumps(data)} -->"


# ---- commands ---------------------------------------------------------------

def updates():
    import judge
    waiting = []
    for listed in load("plugins.json", []):
        repo = repo_path(listed["repository"])
        try:
            releases = newest(repo) if repo else {}
        except (urllib.error.URLError, TimeoutError) as error:
            print(f"::warning::{listed['id']}: {error}")
            continue
        for channel, release in releases.items():
            try:
                update(listed, repo, channel, release)
            except (urllib.error.URLError, TimeoutError, judge.Unavailable) as error:  # Next run tries again
                print(f"::warning::{listed['id']} {release['version']}: {error}")
                waiting += [listed["id"]] if isinstance(error, judge.Unavailable) else []
    if not waiting:
        try:
            read_one_unread()
        except judge.Unavailable as error:
            waiting.append(str(error))
    if waiting:
        sys.exit("Claude can't be reached. Waiting for it: " + ", ".join(waiting))  # A failed run emails the maintainer


def update(listed: dict, repo: str, channel: str, release: dict):
    pid = listed["id"]
    channels = channels_of(pid)
    old = channels.get(channel)
    if str(release["assetId"]) in load("held.json", {}).get(pid, {}):
        return
    # A zip replaced on a release that was approved has a new asset id, and is reviewed again
    if any(c["assetId"] == release["assetId"] for c in channels.values()):
        return
    base = old or channels.get("stable")
    if old and version_key(release["version"]) < version_key(old["version"]):
        return
    try:
        decision, plugin, summary, reasons = review(repo, release, base)
        if plugin.id != pid:
            raise AuthorProblem(f"The plugin's id is `{plugin.id}`, but it is listed as `{pid}`.")
    except AuthorProblem as problem:
        issue = github(f"repos/{REPO}/issues", "POST", {
            "title": f"{listed['name']} {release['version']} wasn't published", "labels": ["author"],
            "body": f"@{repo.split('/')[0]}: ncSender didn't publish [this release]({release['page']}).\n\n{plain(str(problem))}\n\n"
                    "Fix it in a new release; it is picked up by itself. Users keep the version they have."})
        hold(pid, release, "author", issue["number"])
        return print(f"{pid} {release['version']}: author ({problem})")
    print(f"{pid} {release['version']} {channel}: {decision} {reasons}")
    if decision == "approve":
        return publish(repo, channel, release, plugin, "bot")
    issue = github(f"repos/{REPO}/issues", "POST", {
        "title": f"Review {listed['name']} {release['version']}", "labels": ["needs-review"], "assignees": [MAINTAINER],
        "body": report(listed["name"], plugin.version, release, summary, reasons, base) + marker(repo, channel, release, plugin)})
    hold(pid, release, "person", issue["number"])


def read_one_unread():
    """Plugins that were live before the bot: one a run, so the subscription isn't used up at once."""
    for listed in load("plugins.json", []):
        repo = repo_path(listed["repository"])
        for channel, release in channels_of(listed["id"]).items():
            if release["by"] != "baseline" or repo.split("/")[0] in TRUSTED_OWNERS:
                continue
            release = {"notes": "", "page": f"https://github.com/{repo}/releases/tag/{release['tag']}", **release}
            decision, plugin, summary, reasons = review(repo, release, None)
            print(f"{plugin.id} {plugin.version} (already live): {decision} {summary} {reasons}")
            if decision == "person":
                github(f"repos/{REPO}/issues", "POST", {
                    "title": f"Review {listed['name']} {plugin.version} (already live)", "labels": ["needs-review"], "assignees": [MAINTAINER],
                    "body": report(listed["name"], plugin.version, release, summary, reasons, None).replace(
                        "Until then users don't see it.", "It was listed before the bot, so users have it now. `rejected` takes it out of the Plugin Manager.")
                    + marker(repo, channel, release, plugin)})
            approved = load("approved.json", {})
            approved[plugin.id][channel]["by"] = "bot" if decision == "approve" else "baseline, asked"
            return save("approved.json", approved)


def submission(number: int):
    issue = github(f"repos/{REPO}/issues/{number}")
    link = re.search(r"https://github\.com/[^\s)>\]]+", issue["body"] or "")
    repo = repo_path(link[0]) if link else None
    unlabel(number, "author", "needs-review")
    try:
        if not repo:
            raise AuthorProblem("I couldn't find the link to your plugin's GitHub repository.")
        try:
            releases = newest(repo)
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
            raise AuthorProblem("That repository doesn't exist or isn't public.")
        if not releases:
            raise AuthorProblem("The repository has no release with a plugin `.zip` attached.")
        # Each check reads the whole plugin; don't let one issue ask forever
        mine = [c for c in github(f"repos/{REPO}/issues/{number}/comments?per_page=100") if c["user"]["login"] == "github-actions[bot]"]
        if len(mine) >= 6:
            return github(f"repos/{REPO}/issues/{number}/assignees", "POST", {"assignees": [MAINTAINER]})
        channel = "stable" if "stable" in releases else "beta"
        release = releases[channel]
        owner, login = repo.split("/")[0].lower(), issue["user"]["login"]
        ask_first = []
        if login != MAINTAINER and owner != login.lower():
            ask_first.append(f"{login} submitted it but doesn't own the repository")
        if owner not in known_authors():
            ask_first.append("it is this author's first plugin")
        import judge
        try:
            decision, plugin, summary, reasons = review(repo, release, None)
        except judge.Unavailable:
            return github(f"repos/{REPO}/issues/{number}/assignees", "POST", {"assignees": [MAINTAINER]})
        taken = next((p for p in load("plugins.json", []) if p["id"] == plugin.id), None)
        if taken:
            same = repo_path(taken["repository"]) == repo
            raise AuthorProblem("It is already listed. New releases are picked up by themselves." if same
                                else f"The id `{plugin.id}` is already used by another plugin. Pick your own.")
        if plugin.id.startswith("com.ncsender.") and repo.split("/")[0] not in TRUSTED_OWNERS:
            raise AuthorProblem("Ids starting with `com.ncsender.` are for ncSender's own plugins. Use your own name.")
        for field in ("description", "icon"):
            if not plugin.manifest.get(field):
                raise AuthorProblem(f"manifest.json needs `{field}`: the Plugin Manager shows it.")
    except AuthorProblem as problem:
        return comment(number, f"Not added yet: {plain(str(problem))}\n\nFix it, then comment `/check` here.", ["author"])
    if decision == "approve" and not ask_first:
        publish(repo, channel, release, plugin, "bot")
        return comment(number, f"**{plain(plugin.manifest['name'])} {plain(plugin.version)}** is approved. It appears in the Plugin Manager "
                               "within the hour, and your new releases are picked up by themselves.", ["approved"], close=True)
    github(f"repos/{REPO}/issues/{number}/assignees", "POST", {"assignees": [MAINTAINER]})
    comment(number, report(plugin.manifest["name"], plugin.version, release, summary, ask_first + reasons, None)
            + marker(repo, channel, release, plugin), ["needs-review"])


def decided(number: int):
    """Only run for the maintainer's label (see the workflow). Publishes exactly the file that was reviewed."""
    issue = github(f"repos/{REPO}/issues/{number}")
    labels = {label["name"] for label in issue["labels"]}
    texts = [issue] + github(f"repos/{REPO}/issues/{number}/comments?per_page=100")
    # Anyone can write a marker; only the bot's counts.
    found = [m[1] for t in texts if t["user"]["login"] == "github-actions[bot]" for m in [MARKER.search(t["body"] or "")] if m]
    if not found or "needs-review" not in labels:
        return print("Nothing to decide here.")
    data = json.loads(found[-1])
    if "rejected" in labels:
        hold(data["id"], data, "rejected", number)
        approved = load("approved.json", {})
        if any(c["assetId"] == data["assetId"] for c in channels_of(data["id"]).values()):
            # It was live. `blocked` keeps the apps from looking for it anywhere else.
            left = {k: c for k, c in channels_of(data["id"]).items() if c["assetId"] != data["assetId"]}
            approved[data["id"]] = left or {"blocked": True}
            save("approved.json", approved)
        unlabel(number, "needs-review")
        return comment(number, "Not published. A new release is reviewed again.", close=True)
    try:
        plugin = Plugin(download(data["url"]))
    except (AuthorProblem, urllib.error.HTTPError):
        plugin = None
    if not plugin or plugin.sha256 != data["sha256"]:
        unlabel(number, "needs-review", "approved")
        return comment(number, "The release was replaced since it was reviewed, so it wasn't published. The new one is reviewed on its own.", close=True)
    publish(data["repo"], data["channel"], data, plugin, MAINTAINER)
    save("known-files.json", remember(plugin, load("known-files.json", {})))
    unlabel(number, "needs-review")
    comment(number, f"**{plain(plugin.manifest['name'])} {plain(plugin.version)}** is approved. It appears in the Plugin Manager within the hour.", close=True)


def baseline():
    for listed in load("plugins.json", []):
        repo = repo_path(listed["repository"])
        for channel, release in newest(repo).items():
            try:
                plugin = Plugin(download(release["url"]))
                if plugin.id != listed["id"]:
                    raise AuthorProblem(f"id is {plugin.id}")
                publish(repo, channel, release, plugin, "baseline")
                print("ok ", listed["id"], channel, plugin.version)
            except AuthorProblem as problem:
                print("BAD", listed["id"], channel, release["version"], problem)


if __name__ == "__main__":
    command, *args = sys.argv[1:] or ["help"]
    commands = {"updates": updates, "submission": submission, "decided": decided, "baseline": baseline}
    if command not in commands:
        sys.exit(__doc__)
    commands[command](*map(int, args))
