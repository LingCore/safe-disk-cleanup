---
name: safe-disk-cleanup
description: Free disk space on a Mac or Windows PC without risking the user's data - measure, investigate, sort into tiers, get the user's yes, then use the owning tool's own clean command or a checksum-verified, reversible move to another disk. Read it BEFORE running any command that deletes, moves or empties files to free space, including "just" caches, build folders, node_modules, temp folders, WinSxS, WSL or Docker disks, simulators or a virtual machine. Use whenever the user says the disk or drive C is full, asks to clean up, free space, delete caches or build junk, or asks what takes up space (清理磁盘、清理C盘、C盘满了、C盘爆红、磁盘满了、系统盘爆了、清缓存、清理编译缓存、空间不足、什么占地方、删垃圾文件), and when a command fails with "No space left on device" or "There is not enough space on the disk".
license: MIT
compatibility: macOS, or Windows 10/11, with Python 3.9 or later (on Windows not the Microsoft Store edition). The move tool needs a second volume with free space.
metadata:
  author: LingCore
  version: "1.1.0"
---

# Safe disk cleanup

A wrong delete usually cannot be undone: SSDs erase freed blocks soon after (TRIM), and an apology brings nothing back. So the aim is not to be careful, it is that **a mistake does not cost any data**.

1. **Move rather than delete.** If another disk has room, a verified move frees the same space and can be undone.
2. **Let the owning tool clean its own cache.** Do not reach into cache folders by hand.
3. **When unsure, leave it and ask.** Ten gigabytes less is fine, one file too many is not.

Talk to the user in their language. Before anything else read the file for this system, which holds its commands, traps and places:

- macOS: `references/macos.md`
- Windows: `references/windows.md`

If `references/local-notes.md` exists, read it too: it holds what earlier cleanups on this machine moved and what the user decided.

## Forms never to use

These come from real accidents, or work the same way. Reordering flags, using an alias or another shell, or wrapping it in a script changes nothing. The file for the system lists more.

| Never | Why |
|---|---|
| A forced recursive delete (`rm -rf`, `Remove-Item -Recurse -Force`, `rd /s /q`, `del /s`) on anything the user already had | Reported in December 2025: `rm -rf tests/ patches/ plan/ ~/` wiped a home folder because of the stray `~/` at the end |
| `~`, variables (`$VAR`, `%VAR%`, `$env:VAR`), `*` or `..` in the path of something to be removed | The shell expands it before the command sees it. With an empty variable, `"$D"/x` is `/x` and `%D%\x` is `\x` |
| Piping or looping any search into a removal (`find -delete`, `xargs rm`, `Get-ChildItem … \| Remove-Item`, `for /f … del`) | One wrong condition takes everything, and no list remains. Make the list, have it read, then act on full literal paths |
| `git clean -fdx`, `git checkout .`, `git reset --hard` | Uncommitted work and ignored local settings go too |
| `sudo` or an administrator shell with any removal | "Access denied" is the last safety net |
| Mirroring a folder onto another (`robocopy /MIR`, `rsync --delete`) | It deletes whatever the target has and the source has not |
| Emptying the Trash or Recycle Bin, "cleaner" apps | Far too broad, and the user may still want something in there |

What you created yourself in this session's scratch folder may be removed: list it first, then remove it by its full literal path, without force flags.

**If a permission prompt or a safety check stops a command, stop there.** Do not split it, reword it, encode it, or run it through another tool. Tell the user what you wanted to do and why, and leave the decision to them. Write commands plainly, with the full paths in them, so that both the check and the user can read what will happen.

## Workflow

### 1. Measure (read-only)

Use the commands in the file for the system. Start at the top and drill down into the largest folders.

**Folder sizes overstate.** Files can share their data (clones on APFS, hard links on both systems), yet most tools count every one in full. Measure big items with the bundled tool, which reports what is really theirs. `<skill>` stands for the folder this file is in; on Windows write `python` or `py` for `python3`:

```
python3 -I <skill>/scripts/safeclean.py size "/full/path" …
```

### 2. Investigate

Answer four questions for every candidate. The file for the system covers common places; read the lines that apply.

- **What is it, and what made it?** If you cannot say, leave it.
- **Does it come back by itself?** Build output does. Chats, session logs, virtual machines, WSL and Docker disks, app data inside simulators, signing keys and licence files do not. Something that would have to be downloaded again by the tens of gigabytes is also a question for the user.
- **Is anything using it?** An old modification date does not prove that nobody does: programs get started from folders that have not changed for days. Look at running programs and at project settings that point there.
- **Is something else mixed in?** "Temporary" folders sometimes hold the only backup of a licence or a key, and build folders sometimes hold finished installers that a clean command would take along.

Scratch folders of AI agents belong to a session. Find out which, and leave sessions that are still running alone.

### 3. Sort into tiers

| Tier | What | What to do |
|---|---|---|
| A | Build and package-manager caches with an official clean command | Covered by the user's request to clean up. Do it, then report |
| B | Build output that can be made again but has no clean command | Quarantine on another disk, then report |
| C | Large, useful, or costly to get back: virtual machines, WSL and Docker disks, AI models, simulators, apps, previous Windows versions, other sessions' scratch files | Ask about each one and say what follows from it |
| D | Personal files, chats, session logs, keys, licences, cloud folders, system folders | Leave alone. Report the size, and let the user clean it inside the app |

Between two tiers, take the more careful one. Project source code is always D. Building up a list of projects with uncommitted or unpushed work is a service worth offering: those exist only on this disk.

### 4. Act

**Tier A:** the official commands in the file for the system. Use a dry run first where there is one. Do not add `--force` to get past an "in use" lock.

**Tier B, and whatever the user approved in tier C:** the bundled tool. It has no delete command. It copies to another volume, flushes the copy to the device, compares every file by SHA-256, writes a manifest, checks that the original did not change and that no program it can see has it open, and only then removes the original. On macOS it cannot see programs of other users or of the system; close what might use the item.

```
python3 -I <skill>/scripts/safeclean.py check "/full/path" …
python3 -I <skill>/scripts/safeclean.py quarantine --dest "<other disk>/cleanup-quarantine" --reason "…" "/full/path" …
python3 -I <skill>/scripts/safeclean.py relocate "/old/path" --to "<other disk>/new/path" --manifest-dir "<other disk>/cleanup-quarantine" --link
python3 -I <skill>/scripts/safeclean.py restore "<other disk>/cleanup-quarantine/<batch>/manifest.json" --item N
```

The last three only print what they would do. Read that, then run the same line with `--apply`.

- `quarantine` is for things on their way out. `relocate` is for things still in use; `--link` leaves a link (on Windows a junction), so old paths keep working while the other disk is connected.
- `BLOCKED` ends the matter. Do not look for a way around it and do not edit the script to let it through.
- `ASK USER` means: tell the user what that line says. Only after they agreed to **this point for this path** add `--ack "CODE=/full/path"`, for example `--ack "location=/full/path"`. "Just clean everything" is not that. Often a narrower path avoids the question.
- After a relocation, start the program once to see that it works, and say so if you could not.

One batch at a time, with a look at the free space in between. Stop and report when something fails.

**Large moves take minutes.** Run them in the background or with a long time limit, so that your own shell does not end them half-way. If a move was interrupted, nothing is lost, but look before you go on: `manifest.json` in the newest batch gives a `state` for every item.

- `copying…`: the original is untouched under its name. What is in the batch is unfinished and **not a backup**.
- `copy verified, removing the original…`: the copy is complete. The original may be partly removed; `original_while_removing` names what is left of it. `restore` brings it back.
- `moved`: done.

Never clear up after an interruption by hand before you have checked this, and do not delete files named `.safeclean-…` without the user.

**Virtual machines** are moved with their own app's command, after a real shutdown. Check that yourself, because closing the window often only suspends the machine: look at the state the app reports, and for leftover memory files. Make a verified copy on the other disk first, move, then boot once.

**Cleaning the other disk itself:** there is nowhere left to move things to, so a removal there is final. If that disk has room, leave it. Otherwise ask about each item, and before removing a spare copy check that the original is there and works.

### 5. Check and report

Go by the difference in free space, not by the sum of what was removed. If they do not match, say so. A common reason: an uninstaller only moved the app to the Trash, so the space comes back once the user empties it.

Keep the report short:

1. Free space before and after.
2. What was done: size, why it was safe, how to undo it.
3. What the user has to decide, largest first, with one line each on the consequences and your advice.
4. Large items left alone, and why.

Also say what applies: that things moved to an external disk need it connected, and that other disks are often not part of the backup. If no backup is set up at all, mention it.

The user decides when the quarantine is deleted. Suggest two weeks.

Finally, note in `references/local-notes.md` what moved where and what the user wants kept. That file is private to this machine; never publish it.
