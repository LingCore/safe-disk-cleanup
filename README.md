# Safe Disk Cleanup · 安全清理磁盘

**让 AI 帮你清理 Mac 和 Windows 磁盘，又不怕它删错东西。**
**Let an AI agent free up your Mac or PC without betting your data on it.**

![macOS](https://img.shields.io/badge/macOS-black) ![Windows](https://img.shields.io/badge/Windows-10%20%2F%2011-0078D4) ![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-blue) [![MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[中文](#中文) · [English](#english)

> [!WARNING]
> 使用前请先备份，并阅读[免责声明](#免责声明)。Back up first, and read the [disclaimer](#disclaimer).

---

## 中文

### 这是什么

一个给 AI 编程助手用的 skill（一份操作规程，加一个小工具）。你说一句“磁盘满了，帮我清理”，AI 会按这份规程来做，而不是直接去删文件。

起因是一类真实事故：有人让 AI 清理旧项目，它执行的 `rm -rf` 末尾多了一个 `~/`，整个主目录就没了。固态硬盘上删掉的东西基本找不回来。

### 它怎么保证安全

- **能移走就不删除。** 东西先复制到另一块盘，写入硬盘，逐个文件比对 SHA-256，全部一致后才移除原件。每次都留清单，可以还原。中途断电或程序被关掉，也总有一份是完整的。
- **工具里没有删除命令。** 默认只演练，加上 `--apply` 才真正执行。
- **缓存用官方命令清。** 例如 `uv cache prune`、`cargo clean`，不直接动缓存文件夹。
- **拿不准就问你。** 虚拟机、AI 模型、模拟器、应用，每一项都单独问。
- **这些一律拒绝：** 主目录、系统目录、密钥、照片图库、整块磁盘、软链接和目录联接、带 `~` 或 `*` 的路径、正在被程序使用的文件、云盘文件夹。
- **Windows 上还会避开：** WinSxS 和 Installer 目录、WSL 和 Docker 的虚拟磁盘、其他用户的文件夹。

它还会识别虚高的数字：有些文件夹显示 28 GB，实际只占 0.01 GB，删了也没用。

### 安装

Claude Code，macOS：

```bash
git clone https://github.com/LingCore/safe-disk-cleanup.git ~/.claude/skills/safe-disk-cleanup
```

Claude Code，Windows（PowerShell）：

```powershell
git clone https://github.com/LingCore/safe-disk-cleanup.git "$env:USERPROFILE\.claude\skills\safe-disk-cleanup"
```

其他支持 `SKILL.md` 的 AI 助手，放进它的 skills 文件夹即可，文件夹名保持 `safe-disk-cleanup`。

需要 Python 3.9 以上：

- **macOS**：Apple 命令行工具自带的就够。
- **Windows 10 / 11**：从 python.org、winget 或 uv 安装。**微软商店版不行**，Windows 会让它看到一个假的 `AppData`，工具会拒绝运行。

移动文件需要另一块有空间的磁盘；没有的话，仍然可以分析占用和清理缓存。

### 使用

直接对 AI 说：

- “C 盘快满了，帮我清理一下”
- “看看什么东西占地方，先别删”
- “把不常用的大文件移到外接硬盘”

也可以单独用里面的工具（Windows 上把 `python3` 换成 `python`，路径写成 `"D:\旧项目\build"` 这样，用普通终端，不要用管理员身份）：

```bash
cd ~/.claude/skills/safe-disk-cleanup

# 量真实占用
python3 -I scripts/safeclean.py size ~/Library/Caches

# 只检查能不能移，什么都不改
python3 -I scripts/safeclean.py check /完整/路径

# 移到另一块盘（先演练，确认后再加 --apply）
python3 -I scripts/safeclean.py quarantine --dest /Volumes/移动硬盘/cleanup-quarantine /完整/路径

# 还原
python3 -I scripts/safeclean.py restore /Volumes/移动硬盘/cleanup-quarantine/批次/manifest.json
```

运行测试（只用临时的假文件。macOS 会自动建一个临时磁盘映像；Windows 要先用 `SAFECLEAN_TEST_VOLUME` 指定一块备用盘，例如 `T:\`）：

```bash
python3 -I tests/test_safeclean.py
```

### 已知的限制

- Skill 是写给 AI 的指导，不是强制措施，AI 仍可能不遵守。请保留 AI 助手的权限确认，不要关掉。
- 比对的是文件名、类型、大小、内容、链接指向，以及 macOS 的扩展属性和 Windows 的附加数据流。文件权限不比对；Windows 上副本只有你、管理员和系统能读，还原后沿用所在文件夹的权限。
- macOS 上看不到其他用户或系统进程打开的文件，移动之前请先关掉可能用到它们的程序。
- 测试环境：macOS 27（Apple 芯片），Windows 11（ARM 虚拟机，x64 和 ARM 版 Python 3.9、3.12、3.14）。真实断电测试只在 Windows 虚拟机上做过，macOS 上测的是中途强行结束程序。没有在 Windows 10 和 x64 实体机上测过。不支持 Linux。

### 免责声明

本项目按“现状”提供，**不提供任何明示或暗示的担保**，包括但不限于适销性、特定用途适用性，以及不会造成数据丢失的担保。

- 清理、移动和删除文件本身就有风险。上面的措施能降低风险，**不能消除风险**。
- 使用前请自行备份重要数据，并确认备份可以恢复。移到另一块盘的文件不等于备份。
- AI 可能误解指令、判断错误，或不按本规程执行。**每一步操作是否执行，由你决定，后果也由你承担。**
- 在法律允许的最大范围内，作者和贡献者不对因使用或无法使用本项目造成的任何损失负责，包括数据丢失、系统故障、业务中断和任何间接损失。
- 请只在你自己的，或者已获授权的设备上使用。
- 本项目与 Apple、Microsoft、Anthropic 以及文中提到的其他公司和产品没有关联，也未获其认可。相关名称和商标归各自所有者所有。

使用本项目即表示你已阅读并接受以上内容。不同意的话，请不要使用。

### 许可证

[MIT](LICENSE) © 2026 LingCore

---

## English

### What it is

A skill for AI coding agents: a written procedure plus one small tool. Say "my disk is full, clean it up" and the agent follows this procedure instead of reaching for `rm`.

It exists because of a real kind of accident: someone asked an agent to tidy an old project, the `rm -rf` it ran had a stray `~/` at the end, and the whole home folder was gone. On an SSD, deleted files can rarely be recovered.

### How it keeps data safe

- **Move rather than delete.** Items are copied to another disk, flushed to the device and compared file by file with SHA-256. Only then is the original removed. Every batch has a manifest and can be restored. If the power fails or the program is killed half-way, one of the two is always complete.
- **The tool has no delete command.** It only rehearses unless you add `--apply`.
- **Caches are cleaned by their own tools**, such as `uv cache prune` or `cargo clean`, never by hand.
- **When unsure, it asks.** Virtual machines, AI models, simulators and apps are each a separate question.
- **Always refused:** your home folder, system folders, keys, photo libraries, whole disks, symbolic links and junctions, paths with `~` or `*`, files a program has open, and cloud folders.
- **On Windows also:** WinSxS and the Installer folder, WSL and Docker disks, other users' folders.

It also sees through inflated numbers: a folder that shows 28 GB may really own 0.01 GB, so removing it frees nothing.

### Install

Claude Code on macOS:

```bash
git clone https://github.com/LingCore/safe-disk-cleanup.git ~/.claude/skills/safe-disk-cleanup
```

Claude Code on Windows (PowerShell):

```powershell
git clone https://github.com/LingCore/safe-disk-cleanup.git "$env:USERPROFILE\.claude\skills\safe-disk-cleanup"
```

For other agents that read `SKILL.md`, put it in their skills folder and keep the folder name `safe-disk-cleanup`.

You need Python 3.9 or later:

- **macOS**: the one in Apple's Command Line Tools is enough.
- **Windows 10 / 11**: from python.org, winget or uv. **Not the Microsoft Store edition**: Windows shows it a redirected `AppData`, so the tool refuses to run.

Moving files needs a second disk with free space. Without one, it can still analyse usage and clean caches.

### Use

Just tell your agent:

- "My disk is almost full, please clean it up."
- "Show me what takes up space, but don't delete anything yet."
- "Move large things I rarely use to the external drive."

Or use the tool by itself (on Windows write `python` for `python3`, paths like `"D:\old project\build"`, and use a normal terminal, not an administrator one):

```bash
cd ~/.claude/skills/safe-disk-cleanup

# measure what is really used
python3 -I scripts/safeclean.py size ~/Library/Caches

# check whether something may be moved, change nothing
python3 -I scripts/safeclean.py check /full/path

# move to another disk (rehearses first; add --apply to do it)
python3 -I scripts/safeclean.py quarantine --dest /Volumes/External/cleanup-quarantine /full/path

# put it back
python3 -I scripts/safeclean.py restore /Volumes/External/cleanup-quarantine/BATCH/manifest.json
```

Run the tests (they use only made-up files. macOS creates a temporary disk image; on Windows name a spare drive in `SAFECLEAN_TEST_VOLUME` first, for example `T:\`):

```bash
python3 -I tests/test_safeclean.py
```

### Known limits

- A skill is guidance for an AI, not enforcement. The agent may still ignore it, so keep its permission prompts switched on.
- Compared are names, types, sizes, contents and link targets, plus extended attributes on macOS and alternate data streams on Windows. File permissions are not compared; on Windows the copy is readable by you, administrators and the system only, and a restored item takes the permissions of its folder.
- On macOS, files opened by other users or by system processes cannot be seen. Close programs that might use the files before moving them.
- Tested on macOS 27 (Apple silicon) and Windows 11 (ARM virtual machine, x64 and ARM builds of Python 3.9, 3.12 and 3.14). Real power cuts were tested on the Windows virtual machine only; on macOS the program was killed half-way instead. Not tested on Windows 10 or on a physical x64 PC. Linux is not supported.

### Disclaimer

This project is provided "as is", **without warranty of any kind**, express or implied, including but not limited to merchantability, fitness for a particular purpose, and any warranty that no data will be lost.

- Cleaning, moving and deleting files is risky by nature. The measures above reduce that risk; they **do not remove it**.
- Back up important data first and make sure the backup can be restored. Files moved to another disk are not a backup.
- An AI can misread a request, judge wrongly or not follow this procedure. **You decide whether each step is carried out, and you bear the consequences.**
- To the fullest extent permitted by law, the author and contributors are not liable for any loss arising from the use of, or inability to use, this project, including data loss, system failure, business interruption and any indirect damage.
- Use it only on devices you own or are authorised to manage.
- This project is not affiliated with or endorsed by Apple, Microsoft, Anthropic or any other company or product mentioned. Names and trademarks belong to their owners.

By using this project you confirm that you have read and accept the above. If you do not agree, do not use it.

### License

[MIT](LICENSE) © 2026 LingCore
