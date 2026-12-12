# Windows 10 and 11

Checked in December 2026. Tools change; if a command's help disagrees with this file, believe the help. Menu names differ between Windows versions.

## Before you start

The tool needs Python 3.9 or later from python.org, winget (`winget install Python.Python.3.13`) or uv. Python from the Microsoft Store does not work: Windows shows it a redirected `AppData`, so it would look at and change the wrong folders. The tool notices this and refuses. `python.exe` in `WindowsApps` is often only a placeholder that opens the Store.

Use a normal terminal, not one run as administrator; the tool refuses that too. Commands here are for PowerShell. In `cmd` and Git Bash quoting differs, so always quote paths. The tool takes `C:\a b` and `C:/a b`.

## Measure

```powershell
Get-Volume | Sort-Object DriveLetter | Format-Table DriveLetter, FileSystemLabel, FileSystemType, DriveType, SizeRemaining, Size
Get-ChildItem -LiteralPath $env:USERPROFILE -Directory -Force -ErrorAction SilentlyContinue | Select-Object -ExpandProperty FullName
python -I <skill>\scripts\safeclean.py size "C:\Users\me\AppData\Local" "C:\Users\me\source"
```

Settings > System > Storage shows the same by category, which is the quickest overview for the user.

Explorer and most scripts count hard links in full. `C:\Windows\WinSxS` always looks far too big for that reason; in an administrator shell `Dism.exe /Online /Cleanup-Image /AnalyzeComponentStore` (read-only) tells its real size and whether cleaning is recommended.

## Also never

- Delete anything by hand in `C:\Windows`, above all `WinSxS` ("may severely damage your system so that your PC might not boot") and `C:\Windows\Installer` (needed to repair, update and remove programs; Microsoft says it should not be deleted), or in `Program Files` and `ProgramData`.
- `wsl --unregister`: "all data, settings, and software associated with that distribution will be permanently lost".
- `docker system prune --volumes`, `docker volume prune`: volumes are where databases live.
- `vssadmin delete shadows`, `diskpart clean`, `format`, `Clear-RecycleBin`, `Dism … /ResetBase` without the user's word (installed updates can then no longer be uninstalled).
- `takeown` or `icacls … /grant` to get past "access denied".
- Trust that a recursive delete stops at a junction. On Windows 11 (build 26300) `rd /s`, `Remove-Item -Recurse` and `del /s` did stop in our test, but other tools and versions may go on into the folder it points to.
- Registry cleaners, and changing `LongPathsEnabled` or Developer Mode just for a cleanup.

Two traps in paths: `C:\PROGRA~1` is a short name for another folder, and a path built from an unset variable starts at the root of the drive.

**The Recycle Bin is not a safety net for scripts.** `Remove-Item` and `del` do not use it, and items too large for it are deleted for good. If there is no second disk, let the user delete in Explorer.

## Tier A: there is an official command

| Place | Command | Notes |
|---|---|---|
| `%LOCALAPPDATA%\uv\cache` | `uv cache prune` | Documented as safe to run periodically; modifying the folder directly is "never safe". Waits while other uv commands run; do not add `--force` |
| `%LOCALAPPDATA%\npm-cache` | `npm cache clean --force` | The command itself demands `--force`. Leave `_npx` alone, running tools may live there |
| pip cache | `python -m pip cache purge` | |
| `%LOCALAPPDATA%\NuGet\v3-cache` | `dotnet nuget locals http-cache --clear` | `dotnet nuget locals all --list` shows every place |
| Cargo `target` | `cargo clean --manifest-path <project>\Cargo.toml --dry-run`, then without `--dry-run` | Not while cargo or rustc is running, or a program runs from `target`. It removes the whole folder, so look for packaged installers (`.msi`, `.exe`, `.msix`) in it first |
| Go build cache | `go clean -cache` | `-modcache` also removes downloaded modules |
| Docker build leftovers | `docker system df`, then `docker builder prune` | Look at the first before the second. The space returns to Windows only when the virtual disk shrinks |

## System space: let Windows do it, with the user

These need administrator rights or the Settings app, so explain them and leave the click to the user.

| What | Official way | Consequence |
|---|---|---|
| Temporary files, update leftovers | Settings > System > Storage > Temporary files, or Cleanup recommendations | Read the list with the user. Untick **Downloads** and the Recycle Bin unless they want them emptied |
| `Windows.old` | The same page, "Previous version of Windows" | Windows removes it by itself ten days after an upgrade. Removing it earlier "can't be undone": there is no way back to the previous version |
| Component store | Scheduled by Windows. By hand: `Dism.exe /Online /Cleanup-Image /StartComponentCleanup` | Previous versions of components go at once, without the usual 30 days. Without `/ResetBase` |
| `hiberfil.sys` | `powercfg.exe /hibernate off` | No hibernation, no hybrid sleep, no fast startup. Comes back with `/hibernate on` |
| Storage Sense | Settings > System > Storage | Off by default. Leave the Downloads option at "Never" |

## Tier C: ask first

| Place | What to know |
|---|---|
| WSL disks (`ext4.vhdx`, under `%LOCALAPPDATA%\wsl` or `…\Packages\<distro>\LocalState`) | Often the largest file on a developer's PC. Microsoft warns against moving or editing it with Windows tools, so the tool blocks the usual places. A disk the user put elsewhere only raises a question; never move it by hand either. Newer versions have `wsl --manage <distro> --move <folder>`; check `wsl --help`. Before that `wsl --shutdown`, and a backup on the other disk with `wsl --export <distro> <file.tar>` |
| Docker Desktop's disk (`%LOCALAPPDATA%\Docker`) | Move it in Docker Desktop under Settings > Resources > Advanced > Disk image location. Back up volumes first; users have reported losing them |
| Hyper-V, VMware, VirtualBox machines | Move with the program's own function, after a real shutdown |
| Visual Studio package cache (`%ProgramData%\Microsoft\VisualStudio\Packages`) | Not by hand. `vs_installer.exe … --nocache` stops keeping packages; repairs then download again |
| Android virtual devices (`%USERPROFILE%\.android\avd`) | Delete with Android Studio's device manager. For a move, the `.ini` beside the device holds its path |
| `%USERPROFILE%\.nuget\packages` | `dotnet nuget locals global-packages --clear`. Every project then downloads its packages again; from a private or closed feed they may not come back. Close Visual Studio first |
| Games, apps | Uninstall or move through Settings > Apps or the launcher (Steam, Epic) |
| Local AI models, scratch folders of AI agents | As in the main file. Claude Code keeps scratch files in `%LOCALAPPDATA%\Temp\claude` |
| vcpkg binary cache (`%LOCALAPPDATA%\vcpkg\archives`) | The docs do not say whether it may be deleted. It holds finished builds that can take hours to make again |

## Tier D: do not touch

`%USERPROFILE%\.ssh`, credentials and browser profiles in `AppData`, `%LOCALAPPDATA%\Packages` (data of Store apps), Outlook data files, WeChat and QQ folders in Documents, session logs and memory of AI agents, licence files.

**Cloud folders** (OneDrive, iCloud, Dropbox): deleting or moving away there deletes on every device. Desktop, Documents and Pictures are often inside OneDrive without the user knowing. To save space use "Free up space" in the folder's menu, which keeps the files in the cloud. The tool blocks the cloud folders it can recognise (registered with Windows, or by their usual names) and files whose content is only in the cloud. Ask the user whether there are others.

## What the tool does differently here

- `--link` leaves a junction for a folder. It points to a drive letter: if Windows gives an external disk another letter, the link leads nowhere or to another disk. Suggest fixing the letter in Disk Management. For a single file it needs a symbolic link, which Windows allows only with Developer Mode on.
- The copy can be read by the user, administrators and the system only. File permissions of the original are not copied; a restored item takes those of the folder it returns to. On exFAT and FAT32 there are no permissions at all.
- Files encrypted by Windows (EFS), dedup and other special files are refused.

## Sources

- Component store: <https://learn.microsoft.com/en-us/windows-hardware/manufacture/desktop/clean-up-the-winsxs-folder>, <https://learn.microsoft.com/en-us/windows-hardware/manufacture/desktop/determine-the-actual-size-of-the-winsxs-folder>
- Installer folder: <https://support.microsoft.com/help/2667628>
- Previous version of Windows: <https://support.microsoft.com/en-us/windows/delete-your-previous-version-of-windows-f8b26680-e083-c710-b757-7567d69dbb74>
- Storage Sense: <https://support.microsoft.com/en-us/windows/experience/storage-filemanagement/manage-drive-space-with-storage-sense>
- Hibernation: <https://learn.microsoft.com/en-us/troubleshoot/windows-client/setup-upgrade-and-drivers/disable-and-re-enable-hibernation>
- WSL: <https://learn.microsoft.com/en-us/windows/wsl/disk-space>, <https://learn.microsoft.com/en-us/windows/wsl/basic-commands>
- Docker: <https://docs.docker.com/reference/cli/docker/system/prune/>, <https://docs.docker.com/desktop/settings-and-maintenance/settings/>
- NuGet: <https://learn.microsoft.com/en-us/nuget/consume-packages/managing-the-global-packages-and-cache-folders>
- Visual Studio cache: <https://learn.microsoft.com/en-us/previous-versions/visualstudio/visual-studio-2019/install/disable-or-move-the-package-cache>
- Other tools: see the list in `macos.md`
