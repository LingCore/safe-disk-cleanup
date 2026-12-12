# macOS

Checked in December 2026. Tools change; if a command's help disagrees with this file, believe the help.

## Measure

```bash
df -h /System/Volumes/Data /Volumes/*           # the Data volume tells the truth, not /
tmutil listlocalsnapshots /System/Volumes/Data  # with snapshots, removed files do not free space at once
tmutil destinationinfo                          # is there a backup at all?
cd / && du -xhd1 "$HOME" 2>/dev/null | sort -rh | head -40
```

`-x` stays on one volume. BSD `du` refuses `-a` together with `-d`; with `2>/dev/null` that error looks like an empty folder.

`du` counts APFS clones in full: a browser's `code_sign_clone` folder can show 28 GB and own 0.01 GB. Use `safeclean.py size` for big items.

## Also never

- `simctl delete all`, `tmutil delete…`, `diskutil erase…`, `diskutil apfs delete…`: far too broad, or they remove backups.
- For a folder literally named `~`, `rm -rf ~` removes the home folder.
- Names that begin with `-` are read as options. Use absolute paths, `./` or `--`.

To remove your own scratch files: `ls` them, then `/bin/rm -r -- /full/literal/path`.

**No second disk?** `/usr/bin/trash /full/path` (macOS 15 or later) can be undone too, but frees nothing until the Trash is emptied. Leave the emptying to the user.

## Tier A: there is an official command

| Place | Command | Notes |
|---|---|---|
| `~/.cache/uv` | `uv cache prune` | Documented as safe to run periodically. The docs say it is "never safe" to modify the cache folder directly. Waits while other uv commands run; do not add `--force` |
| `~/.npm/_cacache` | `npm cache clean --force` | The docs see reclaiming disk space as the only reason to do this, and the command itself demands `--force`. Leave `~/.npm/_npx` alone, running tools may live there |
| pip cache | `python3 -m pip cache purge` | |
| Swift package `.build` | `swift package --package-path <project> clean` | First check that no program runs from `.build` |
| Cargo `target` | `cargo clean --manifest-path <project>/Cargo.toml --dry-run`, then without `--dry-run` | Not while cargo or rustc is running, or a program runs from `target`. It removes the whole folder, so look for packaged installers (`.dmg`, `.app`, `.apk`) in it first |
| Go build cache | `go clean -cache` | `-modcache` also removes downloaded modules |
| Hugging Face | `hf cache ls`, `hf cache prune --dry-run` | Ask before removing a whole model |

## Tier C: ask first

| Place | What to know |
|---|---|
| Simulators the current Xcode cannot run | `xcrun simctl list devices unavailable` shows them, `xcrun simctl delete unavailable` deletes them with their apps' data. After an Xcode update these can be simulators the user still needs, so show the list first |
| Simulator runtimes | `xcrun simctl runtime list -v`, then `xcrun simctl runtime delete <id> --dry-run`. Around 8 GB each, downloaded again when needed. Two entries with the same version can serve different devices, so they are not duplicates |
| `~/Library/Developer/CoreSimulator` | Use Xcode's device window or `simctl`, not the Finder. `simctl erase` also wipes the apps' data |
| Virtual machines (`.pvm`, `.utm`, `.vmwarevm`) | Never delete to save space. Move with the app's own function after a real shutdown, for example `prlctl move "<name>" --dst <folder>` for Parallels |
| Android virtual devices, `~/.android/avd` | Delete with Android Studio's device manager or `avdmanager`. For a move, the `.ini` beside the device holds its path |
| Android and game emulators | One large disk image with all apps and logins |
| Local AI models | Can be downloaded again, but tens of gigabytes. Scripts may refer to them by path |
| Scratch folders of AI agents | Often the largest item on a developer's disk, with test exports, frames and debug symbols. Only from sessions that have ended |
| Leftovers of app updates, such as an `updates` folder in `Application Support` | Can hold a complete second copy of the app. Compare its version with the installed one: the same or older is a leftover, newer is an update still waiting |
| Apps | Use the app's own uninstaller if it has one. Copy documents that only exist locally first: some cloud-based apps keep files that were never uploaded in their support folder |

## Usually leave alone

- `~/.cargo/registry`: Cargo restores it by unpacking or downloading again, so it soon grows back. Not while something is building.
- `~/.gradle/caches`: Gradle cleans it by itself after 7 or 30 days.
- `~/.cache/vcpkg/archives`: the docs do not say whether it may be deleted. It holds finished builds that can take hours to make again.
- `/private/var/folders/**`: caches and temporary files managed by the system.
- Browser caches: clean them in the browser's settings. Never touch the profile in `Application Support`.
- `~/Library/Developer/Xcode/DerivedData`: can be made again, but quit Xcode first.

## Tier D: do not touch

`~/.ssh`, `~/.gnupg`, keychains, mail, messages, photo and music libraries, chat apps' data, session logs and memory of AI agents, licence files, `~/Library/Mobile Documents` (iCloud: deleting here deletes on every device; the same goes for Desktop and Documents while iCloud syncs them).

## Sources

- Accidents: <https://www.docker.com/blog/coding-agent-horror-stories-the-rm-rf-incident/>, <https://www.pcworld.com/article/3208043/the-one-command-you-should-never-let-claude-code-or-codex-run.html>
- uv: <https://docs.astral.sh/uv/concepts/cache/> · npm: <https://docs.npmjs.com/cli/v12/commands/npm-cache> · pip: <https://pip.pypa.io/en/stable/cli/pip_cache/>
- Cargo: <https://doc.rust-lang.org/cargo/guide/cargo-home.html>, <https://doc.rust-lang.org/cargo/commands/cargo-clean.html> · Go: <https://pkg.go.dev/cmd/go>
- Gradle: <https://docs.gradle.org/current/userguide/directory_layout.html> · vcpkg: <https://learn.microsoft.com/en-us/vcpkg/consume/binary-caching-overview> · Hugging Face: <https://huggingface.co/docs/huggingface_hub/guides/manage-cache>
- Xcode folders, with answers by Apple engineers: <https://developer.apple.com/forums/thread/812408>
- Storage and the Trash: <https://support.apple.com/en-us/102624>, <https://eclecticlight.co/2026/11/10/dumpster-diving-how-the-trash-works/>
