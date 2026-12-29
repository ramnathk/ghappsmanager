# apps: requirements

A macOS-only CLI that installs and updates apps from GitHub releases, driven by a Markdown manifest.
One Python 3.9 script (standard library only) using `gh` and macOS tools.
First target: Intel x86_64, macOS 15.

## Manifest (`apps.md`)

```
## Apps
- thaw-app/Thaw @ 2.x | pre | app=Thaw.app
- rxhanson/Rectangle @ latest

## Archived
- owner/repo @ 1.4 | app=Foo.app
```

- One bullet per app. Full GitHub URLs are accepted.
- `app=` is needed only when a repo is ambiguous (Thaw's repo also releases Punkto).
- Rewrites change only the affected line, keep a `.bak`, are atomic, and stop if the file changed during the run.
- Malformed or duplicate lines: report the line number, change nothing.

## Behaviour

- **State:** `state.json`, local to each Mac, records tag, version, bundle ID, path and Team ID.
- **New** (not on disk, no state): offer to install.
- **Removed** (not on disk, has state): reinstall, archive (default), delete the line, or skip. Never automatic. Lost state means "new".
- **Archived** entries are ignored. Archiving never uninstalls.
- **Pinned tag:** install exactly that, prereleases included. If incompatible, refuse and suggest alternatives.
- **`latest`:** newest compatible stable release, checking up to five, then ask for a pin. Remember incompatible ones.
- **Compatibility:** check `LSMinimumSystemVersion` and `lipo -archs` before touching the installed app.
- **Downgrade:** only for an exact pin, with a warning. `latest` never downgrades.
- **Finding apps:** bundle ID in `/Applications` and `~/Applications`, then Spotlight. No fuzzy name matching.
- **Already installed by hand:** offer to adopt. Flag App Store copies and leave them alone.
- **Self-updated past a pin:** record the installed version; an exact pin follows it.
- **Install:** DMG and zip automatically; PKG opens Apple's Installer. Old app goes to Trash; restore it on failure.
- **Security:** verify GitHub's digest and the code signature, stop if the Team ID or bundle ID changes, confirm unsigned apps.

## Commands

- `apps`: status (new, current, update, drift, removed, incompatible)
- `apps sync [name]`: show plan, confirm, apply; one failure does not stop the rest
- `apps add <url>`: optional

## Out of scope

`--yes`, scheduling, uninstall, private repos, building from source, kexts/OpenCore/EFI.

## Test required

Manifest rewriting leaves unrelated text byte-for-byte unchanged.

## Decided

1. Version rule is per app: `latest`, `2.x`, `2.1.x` or an exact tag.
2. Stable releases only, unless the line has `| pre`.
3. An app that updated itself is recorded on the next run (including `status`); an exact pin follows it.
4. One Mac; the list lives in this folder.
5. Detailed logs in `logs/apps.log`.
