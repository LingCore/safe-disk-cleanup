---
name: safe-disk-cleanup
description: Free disk space on a Mac without risking the user's data - measure, investigate, sort into tiers, get the user's yes, then use the owning tool's own clean command or a checksum-verified, reversible move to another disk. Read it BEFORE running any command that deletes, moves or empties files to free space, including "just" caches, build folders, node_modules, DerivedData, simulators, /tmp or a virtual machine. Use whenever the user says the disk is full, asks to clean up, free space, delete caches or build junk, or asks what takes up space (清理磁盘、磁盘满了、系统盘爆了、清缓存、清理编译缓存、空间不足、什么占地方、删垃圾文件), and when a command fails with "No space left on device".
license: MIT
compatibility: macOS with Python 3.9 or later (the one in Apple's Command Line Tools is enough). The move tool needs a second volume with free space.
metadata:
  author: LingCore
  version: "1.0.1"
---

# Safe disk cleanup

A wrong delete usually cannot be undone: SSDs erase freed blocks soon after (TRIM), and an apology brings nothing back. So the aim is not to be careful, it is that **a mistake does not cost any data**.

1. **Move rather than delete.** If another disk has room, a verified move frees the same space and can be undone.
2. **Let the owning tool clean its own cache.** Do not reach into cache folders by hand.
3. **When unsure, leave it and ask.** Ten gigabytes less is fine, one file too many is not.

Talk to the user in their language. If `references/local-notes.md` exists, read it first: it holds what earlier cleanups on this machine moved and what the user decided.

## Forms never to use

These come from real accidents, or work the same way. Reordering flags, using an alias or wrapping it in a script changes nothing.

| Never | Why |
|---|---|
| `rm -rf` on anything the user already had | Reported in December 2025: `rm -rf tests/ patches/ plan/ ~/` wiped a home folder because of the stray `~/` at the end |
| `~`, `$VAR`, `*` or `..` in the path of something to be removed | The shell expands it before the command sees it. For a folder literally named `~`, `rm -rf ~` removes the home folder. With an empty variable, `"$D"/x` is `/x` |
| `find … -delete`, `-exec rm`, `xargs rm`, or piping any search into a removal | One wrong condition takes everything, and no list remains. Make the list, have it read, then act on full literal paths |
| `git clean -fdx`, `git checkout .`, `git reset --hard` | Uncommitted work and ignored local settings go too |
| `sudo` with any removal | "Permission denied" is the last safety net |
| `simctl delete all`, `tmutil delete…`, `diskutil erase…`, `diskutil apfs delete…`, emptying the Trash | Far too broad, or it removes backups |

What you created yourself in this session's scratch folder may be removed: `ls` it first, then `/bin/rm -r -- /full/literal/path`, without `-f`.

Names that begin with `-` are read as options. Use absolute paths, `./` or `--`.

**If a permission prompt or a safety check stops a command, stop there.** Do not split it, reword it, or run it through another tool. Tell the user what you wanted to remove and why, and leave the decision to them. Write commands plainly, with the full paths in them, so that both the check and the user can read what will happen.

## Workflow

### 1. Measure (read-only)

```bash
df -h /System/Volumes/Data /Volumes/*           # the Data volume tells the truth, not /
tmutil listlocalsnapshots /System/Volumes/Data  # with snapshots, removed files do not free space at once
cd / && du -xhd1 "$HOME" 2>/dev/null | sort -rh | head -40
```

Drill down from there. `-x` stays on one volume. BSD `du` refuses `-a` together with `-d`; with `2>/dev/null` that error looks like an empty folder.

**`du` overstates.** APFS clones share their data, but `du` counts each one in full: a browser's `code_sign_clone` folder can show 28 GB and own 0.01 GB. Measure big items with the bundled tool, which reports what is really theirs. `<skill>` stands for the folder this file is in:

```bash
python3 -I <skill>/scripts/safeclean.py size /full/path …
```

### 2. Investigate

Answer four questions for every candidate. `references/locations.md` covers common places; read the lines that apply.

- **What is it, and what made it?** If you cannot say, leave it.
- **Does it come back by itself?** Build output does. Chats, session logs, virtual machines, app data inside simulators, signing keys and licence files do not. Something that would have to be downloaded again by the tens of gigabytes is also a question for the user.
- **Is anything using it?** An old modification date does not prove that nobody does: programs get started from folders that have not changed for days. Look at paths in `ps`, at `lsof`, and at project settings that point there.
- **Is something else mixed in?** "Temporary" folders sometimes hold the only backup of a licence or a key, and build folders sometimes hold finished installers that a clean command would take along.

Scratch folders of AI agents belong to a session. Find out which, and leave sessions that are still running alone.

### 3. Sort into tiers

| Tier | What | What to do |
|---|---|---|
| A | Build and package-manager caches with an official clean command | Covered by the user's request to clean up. Do it, then report |
| B | Build output that can be made again but has no clean command | Quarantine on another disk, then report |
| C | Large, useful, or costly to get back: virtual machines, AI models, simulators, apps, other sessions' scratch files | Ask about each one and say what follows from it |
| D | Personal files, chats, session logs, keys, licences, system folders | Leave alone. Report the size, and let the user clean it inside the app |

Between two tiers, take the more careful one. Project source code is always D. Building up a list of projects with uncommitted or unpushed work is a service worth offering: those exist only on this disk.

### 4. Act

**Tier A:** the official commands in `references/locations.md`. Use `--dry-run` first where there is one. Do not add `--force` to get past an "in use" lock.

**Tier B, and whatever the user approved in tier C:** the bundled tool. It has no delete command. It copies to another volume, flushes the copy to the device, compares every file by SHA-256, writes a manifest, checks that the original did not change and that no program has it open, and only then removes the original.

```bash
python3 -I <skill>/scripts/safeclean.py check /full/path …
python3 -I <skill>/scripts/safeclean.py quarantine --dest /Volumes/<disk>/cleanup-quarantine --reason '…' /full/path …
python3 -I <skill>/scripts/safeclean.py relocate /old/path --to /Volumes/<disk>/new/path --manifest-dir /Volumes/<disk>/cleanup-quarantine --link
python3 -I <skill>/scripts/safeclean.py restore /Volumes/<disk>/cleanup-quarantine/<batch>/manifest.json --item N
```

The last three only print what they would do. Read that, then run the same line with `--apply`.

- `quarantine` is for things on their way out. `relocate` is for things still in use; `--link` leaves a symbolic link, so old paths keep working while the other disk is connected.
- `BLOCKED` ends the matter. Do not look for a way around it and do not edit the script to let it through.
- `ASK USER` means: tell the user what that line says. Add the matching `--ack` only after they agreed to **this point for this path**. "Just clean everything" is not that. Often a narrower path avoids the question.
- After a relocation, start the program once to see that it works, and say so if you could not.

One batch at a time, with a look at `df` in between. Stop and report when something fails.

**Virtual machines** are moved with their own app's command, after a real shutdown. Check that yourself, because closing the window often only suspends the machine: look at the state the app reports, and for leftover memory files in the bundle. Make a verified copy on the other disk first, move, then boot once.

**Cleaning the other disk itself:** there is nowhere left to move things to, so a removal there is final. If that disk has room, leave it. Otherwise ask about each item, and before removing a spare copy check that the original is there and works.

**No second disk?** `/usr/bin/trash /full/path` (macOS 15 or later) can be undone too, but frees nothing until the Trash is emptied. Leave the emptying to the user.

### 5. Check and report

Go by the difference in `df`, not by the sum of what was removed. If they do not match, say so. A common reason: an uninstaller only moved the app to the Trash, so the space comes back once the user empties it.

Keep the report short:

1. Free space before and after.
2. What was done: size, why it was safe, how to undo it.
3. What the user has to decide, largest first, with one line each on the consequences and your advice.
4. Large items left alone, and why.

Also say what applies: that things moved to an external disk need it connected, and that other disks are often not part of the backup. If `tmutil destinationinfo` shows no backup at all, mention it.

The user decides when the quarantine is deleted. Suggest two weeks.

Finally, note in `references/local-notes.md` what moved where and what the user wants kept. That file is private to this machine; never publish it.
