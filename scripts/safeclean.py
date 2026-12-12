#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""safeclean - free disk space by moving, never by plainly deleting (macOS and Windows).

  safeclean.py size  PATH...                       real size (shared data is not counted twice)
  safeclean.py check PATH...                       run every safety check, change nothing
  safeclean.py quarantine --dest DIR PATH...       move to DIR on another volume, to be deleted later
  safeclean.py relocate PATH --to NEW --manifest-dir DIR [--link]
                                                   move something still in use to exactly NEW
  safeclean.py restore MANIFEST [--item N]         put things back

quarantine, relocate and restore only print what they would do; add --apply to do it.

There is no delete command. A move copies to another volume, flushes it to the device, compares
every file by SHA-256, writes a manifest, and only then removes the original. Any doubt means
refusal. Provided "as is", without warranty: see LICENSE and the disclaimer in README.md.
"""
import argparse, ctypes, datetime, hashlib, json, os, plistlib, re, shutil, stat, struct, subprocess
import sys, time, unicodedata
from concurrent.futures import ThreadPoolExecutor

ACKS = ("location", "git", "sensitive", "recent")
RECENT_HOURS = 24
KEEP_FREE = 20 * 1024**3  # leave at least this much on the destination
# Libraries and backups that look like one item but hold irreplaceable data.
PRECIOUS = (".photoslibrary", ".musiclibrary", ".tvlibrary", ".imovielibrary", ".fcpbundle",
            ".sparsebundle", ".backupbundle", "backups.backupdb")
# Folders right below a home folder or a drive that a cloud service usually keeps in step.
CLOUD = re.compile(r"^(dropbox|onedrive|google ?drive|googledrive|icloud ?(drive|photos)|box( sync)?|nextcloud|"
                   r"owncloud|pcloud ?drive|mega( ?sync)?|synologydrive|nutstore.*|.*坚果云.*)( [-(].*)?$", re.I)
SENSITIVE = re.compile(
    r"^(\.env(\.(?!example|sample|template).*)?|id_(rsa|dsa|ecdsa|ed25519).*|wallet\.dat|"
    r"licen[cs]e[^/\\]*\.dat|licen[cs]e[_-]?backup.*|credentials?(\.json|\.toml)?|[._]netrc|"
    r".*\.(p12|pfx|jks|keystore|kdbx|mobileprovision|p8|pst|snk))$", re.I)


def die(msg, code=2):
    print("REFUSED: " + msg, file=sys.stderr)
    sys.exit(code)


def gib(n):
    return "%.2f GiB" % (n / 1024**3)


def nfc(s):
    return unicodedata.normalize("NFC", s)


def inside(path, root):
    """Whether path is root or lies below it. Generous on purpose: ignores case and encoding."""
    a, b = nfc(path).casefold(), nfc(root).casefold()
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def with_targets(paths):
    """The same paths, and where they really lead if some of them are links."""
    out = {}
    for p in paths:
        out.setdefault(nfc(p).casefold(), p)
        try:
            real = os.path.realpath(p)
        except OSError:
            continue
        real = real[4:] if real.startswith("\\\\?\\") and not real.startswith("\\\\?\\UNC") else real
        if len(real) > 3:
            out.setdefault(nfc(real).casefold(), real)
    return list(out.values())


class Entry:
    """One file, folder or link. kind: f, d, l, or x for anything else. bad: why it blocks a move."""
    __slots__ = ("kind", "size", "alloc", "mtime_ns", "ident", "nlink", "dev", "mode", "bad")

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw[k])


# ======================================================================================
# macOS
# ======================================================================================
class Mac:
    name = "macOS"

    def __init__(self):
        import fcntl
        self.fcntl = fcntl
        self.libc = ctypes.CDLL(None, use_errno=True)
        import pwd
        # The account's real home, whatever $HOME says; and that one too if it differs.
        self.home = os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
        self.protect_tree, self.protect_self, self.cache_zones = [], [], []
        for home in dict.fromkeys((self.home, os.path.realpath(os.path.expanduser("~")))):
            self._protect(home)
        self.protect_tree = with_targets(self.protect_tree)
        self.protect_self = with_targets(self.protect_self)

    def _protect(self, home):
        def H(*p):
            return os.path.join(home, *p)
        support = H("Library", "Application Support")
        # Nothing at, inside, or above these may ever be touched.
        self.protect_tree += [
            "/System", "/Library", "/usr", "/bin", "/sbin", "/dev", "/cores", "/private/etc",
            "/private/var/db", "/private/var/root", "/private/var/vm", "/private/var/protected",
            "/private/var/run", "/private/var/log",
            H(".ssh"), H(".gnupg"), H(".aws"), H(".azure"), H(".kube"), H(".config"),
            H(".password-store"), H(".claude"), H(".agents"), H(".codex", "sessions"),
            H(".codex", "archived_sessions"),
            H("Library", "Keychains"), H("Library", "Mail"), H("Library", "Messages"),
            H("Library", "Safari"), H("Library", "Photos"), H("Library", "Calendars"),
            H("Library", "Mobile Documents"), H("Library", "CloudStorage"),
            H("Library", "Containers"), H("Library", "Group Containers"),
            H("Library", "Preferences"), H("Library", "Accounts"), H("Library", "Cookies"),
            H("Library", "Biome"), H("Library", "Thunderbird"),
        ] + [os.path.join(support, d) for d in (
            "MobileSync", "AddressBook", "CloudDocs", "Signal", "Claude", "Firefox", os.path.join("Google", "Chrome"),
            "Microsoft Edge", os.path.join("BraveSoftware", "Brave-Browser"))]
        try:  # Desktop and Documents in iCloud: what leaves them leaves every device
            with open(H("Library", "Preferences", "com.apple.finder.plist"), "rb") as f:
                finder = plistlib.load(f)
            if finder.get("FXICloudDriveDesktop") or finder.get("FXICloudDriveDocuments"):
                self.protect_tree += [H("Desktop"), H("Documents")]
        except (OSError, ValueError):
            pass
        # These and everything above them are refused, but items inside are judged on their own.
        self.protect_self += [
            "/Applications", "/Users", "/Users/Shared", "/Volumes", "/opt", "/private/tmp",
            "/private/var/tmp", "/private/var/folders", home, H("Library"), support,
            H("Library", "Caches"), H("Library", "Developer"), H(".cache"), H(".cargo"),
            H(".rustup"), H(".local"), H(".codex"), H("Desktop"), H("Documents"),
            H("Downloads"), H("Movies"), H("Music"), H("Pictures"), H("Applications"),
        ]
        # Only here may something be moved without the user having agreed to that very path.
        self.cache_zones += [H("Library", "Caches"), H(".cache"),
                            H("Library", "Developer", "Xcode", "DerivedData"),
                            "/private/tmp", "/private/var/tmp"]

    def unfit(self):
        return "never run this with sudo" if os.geteuid() == 0 else None

    # ----- paths -----
    def x(self, path):
        """The form to hand to the system."""
        return path

    def parse(self, path):
        """Return (path, None), or (path, why it is not one plain absolute path)."""
        if not path or path != path.strip() or any(ord(c) < 32 for c in path):
            return path, "empty path, or stray space / control character: %r" % path
        if not path.startswith("/"):
            return path, "not an absolute path: %r" % path
        if any(c in path for c in "*?$~`") or ".." in path.split("/") or "//" in path:
            return path, "contains a wildcard, ~, $, .. or //; give the one literal path: %r" % path
        return path.rstrip("/") or "/", None

    def too_high(self, path):
        return len([c for c in path.split("/") if c]) < 3

    def foreign(self, path):
        return None

    def same(self, a, b):
        return nfc(a) == nfc(b)

    def real(self, path):
        """The one true spelling, as the system itself gives it (F_GETPATH)."""
        fd = os.open(path, 0x8000)  # O_EVTONLY
        try:
            return os.fsdecode(self.fcntl.fcntl(fd, 50, b"\0" * 1024).split(b"\0", 1)[0])
        finally:
            os.close(fd)

    def key(self, rel):
        return nfc(rel)  # APFS and HFS+ treat both encodings of a name as one

    def is_volume(self, path):
        return os.path.ismount(path)

    # ----- looking -----
    def entry(self, path):
        st = os.lstat(path)
        m = st.st_mode
        kind = ("f" if stat.S_ISREG(m) else "d" if stat.S_ISDIR(m) else "l" if stat.S_ISLNK(m) else "x")
        bad = None
        if st.st_uid != os.getuid():
            bad = "belongs to another user or the system"
        elif kind == "x":
            bad = "is a socket, pipe or device"
        elif st.st_flags & 0x40000000:  # SF_DATALESS
            bad = "has its content in the cloud, not on this disk"
        elif st.st_flags & (0x2 | 0x20000 | 0x80000) or (kind == "d" and m & 0o700 != 0o700):
            bad = "is locked or read-only, so it could not be removed completely"
        return Entry(kind=kind, size=st.st_size, alloc=st.st_blocks * 512, mtime_ns=st.st_mtime_ns,
                     ident=(st.st_dev, st.st_ino), nlink=st.st_nlink, dev=st.st_dev, mode=m, bad=bad)

    def own_size(self, path, fallback):
        """Bytes that belong to this file alone, i.e. are not shared with an APFS clone."""
        al = struct.pack("=HHIIIII", 5, 0, 0x80000000, 0, 0, 0, 0x8)  # ATTR_CMNEXT_PRIVATESIZE
        buf = ctypes.create_string_buffer(64)
        if self.libc.getattrlist(os.fsencode(path), al, buf, ctypes.c_size_t(64), ctypes.c_uint(0x21)):
            return fallback
        returned = struct.unpack_from("=I", buf.raw, 20)[0]
        return struct.unpack_from("=q", buf.raw, 24)[0] if returned & 0x8 else fallback

    def link(self, path):
        return [os.readlink(path)]

    def link_target(self, path):
        return os.readlink(path)

    # Set by the system for its own purposes, so they may differ between two good copies.
    OWN_ATTRIBUTES = ("com.apple.provenance", "com.apple.macl", "com.apple.quarantine", "com.apple.rootless",
                      "com.apple.lastuseddate#PS", "com.apple.cprotect", "com.apple.fileprovider", "com.apple.decmpfs")

    def attributes(self, path):
        """Digest of the extended attributes (tags, comments, resource forks), or "" without any."""
        raw = os.fsencode(path)
        n = self.libc.listxattr(raw, None, ctypes.c_size_t(0), 0x1)  # XATTR_NOFOLLOW
        if n < 0:
            e = ctypes.get_errno()
            if e in (1, 45, 102):  # EPERM for odd types, ENOTSUP, EOPNOTSUPP
                return ""
            raise OSError(e, os.strerror(e), path)
        names = ctypes.create_string_buffer(n + 1)
        n = self.libc.listxattr(raw, names, ctypes.c_size_t(n), 0x1) if n else 0
        h, found = hashlib.sha256(), False
        for name in sorted(x for x in names.raw[:max(n, 0)].split(b"\0") if x):
            if os.fsdecode(name).startswith(self.OWN_ATTRIBUTES):
                continue
            size = self.libc.getxattr(raw, name, None, ctypes.c_size_t(0), ctypes.c_uint32(0), 0x1)
            buf = ctypes.create_string_buffer(max(size, 0) + 1)
            if size < 0 or self.libc.getxattr(raw, name, buf, ctypes.c_size_t(size), ctypes.c_uint32(0), 0x1) != size:
                raise OSError("cannot read the attribute %r of %s" % (name, path))
            h.update(name + b"\0" + struct.pack("<Q", size) + buf.raw[:size])
            found = True
        return "attributes=" + h.hexdigest() if found else ""

    def folder_extra(self, path):
        return [x for x in (self.attributes(path),) if x]

    def companion(self, path, names):
        """Whether this ._name file only carries the attributes of its neighbour, as on exFAT."""
        name = os.path.basename(path)
        return name.startswith("._") and name[2:] in names and self._volume(path)[1] in ("exfat", "msdos")

    def digest(self, path):
        return " ".join(x for x in (self._hash(path), self.attributes(path)) if x)

    def _hash(self, path):
        h = hashlib.sha256()
        with open(path, "rb") as f:
            self.fcntl.fcntl(f, 48, 1)  # F_NOCACHE: prefer the disk over what is in memory
            for b in iter(lambda: f.read(4 << 20), b""):
                h.update(b)
        return h.hexdigest()

    def snapshot(self):
        """Every open file, running program and working folder this user can see."""
        try:
            out = subprocess.run(["/usr/sbin/lsof", "-nPw", "-Fpcn"], stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, env=dict(os.environ, LC_ALL="en_US.UTF-8"),
                                 timeout=180).stdout
        except Exception as e:
            die("could not list open files (%s); not guessing" % e)
        rows, pid, cmd, seen = [], "", "", set()
        plain = {b"n": b"\n", b"t": b"\t", b"r": b"\r", b"b": b"\b", b"f": b"\f", b"\\": b"\\"}
        for line in out.splitlines():  # lsof escapes backslashes and bytes it cannot print
            if line[:1] == b"p":
                pid = line[1:].decode()
                seen.add(pid)
            elif line[:1] == b"c":
                cmd = line[1:].decode("utf-8", "replace")
            elif line[:2] == b"n/":
                raw = re.sub(rb"\\(x[0-9a-fA-F]{2}|[ntrbf\\])", lambda m: plain.get(m.group(1)) or bytes(
                    [int(m.group(1)[1:], 16)]), line[1:])
                rows.append((raw.decode("utf-8", "replace"), "%s(pid %s)" % (cmd, pid)))
        # In a sandbox lsof sees only a few programs, and says nothing about it.
        mine = {l.split()[0] for l in self._run("/bin/ps", "-axo", "pid=,uid=").decode().splitlines()
                if l.split()[1:] == [str(os.getuid())]}
        if len(mine) < 5 or len(mine & seen) < 0.8 * len(mine):
            die("only the open files of %d of your %d running programs are visible, perhaps because of a "
                "sandbox; not guessing" % (len(mine & seen), len(mine)))
        # An attached disk image is held by a system process that lsof does not show.
        for image in self._images():
            for k in ("image-path", "shadow-path"):
                if image.get(k):
                    rows.append((image[k], "an attached disk image"))
        return rows

    def _run(self, *cmd):
        try:
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=180)
        except Exception as e:
            die("%s failed (%s); not guessing" % (cmd[0], e))
        if r.returncode:
            die("%s failed; not guessing" % cmd[0])
        return r.stdout

    def _images(self):
        return plistlib.loads(self._run("/usr/bin/hdiutil", "info", "-plist")).get("images", [])

    def obstacles(self, root, snap, alone=False, was=None):
        """What keeps root from being moved now. alone: no name leads to it any more, except for
        those who still know it as was."""
        users = sorted({who for f, who in snap if inside(f, root) or (was and inside(f, was))})
        return ["in use right now by: " + ", ".join(users[:8])] if users else []

    # ----- doing -----
    def _volume(self, path):
        """Return (flags, file system, device) of the volume that holds path."""
        buf = ctypes.create_string_buffer(4096)  # struct statfs with 64-bit inodes
        call = getattr(self.libc, "statfs$INODE64", None) if os.uname().machine == "x86_64" else self.libc.statfs
        if call(os.fsencode(path), buf):
            raise OSError(ctypes.get_errno(), "statfs failed", path)
        text = [buf.raw[i:j].split(b"\0", 1)[0].decode("utf-8", "replace") for i, j in ((72, 88), (1112, 2136))]
        return struct.unpack_from("=I", buf.raw, 64)[0], text[0], text[1]

    def unfit_target(self, folder):
        flags, fs, device = self._volume(folder)
        if not flags & 0x1000:  # MNT_LOCAL
            return "the destination must be a disk of this computer, not a network share"
        whole = re.match(r"/dev/disk\d+", device)
        for image in self._images():
            parts = [e.get("dev-entry", "") for e in image.get("system-entities", [])]
            if whole and any(re.match(re.escape(whole.group()) + r"(s\d+)*$", p) for p in parts):
                if image.get("image-path", "").startswith("ram:"):
                    return "the destination is a RAM disk; it is empty after a restart"
                print("note: the destination is a disk image: " + image.get("image-path", "?"))
        return None

    def same_space(self, a, b):
        """Whether two volumes take their space from the same APFS container."""
        (_, fa, da), (_, fb, db) = self._volume(a), self._volume(b)
        base = [re.match(r"/dev/disk\d+", d) for d in (da, db)]
        return fa == fb == "apfs" and all(base) and base[0].group() == base[1].group()

    def make_private(self, path):
        os.chmod(path, 0o700)

    def copy(self, src, dst, private=True):
        # a clean environment: ditto can be told by variables to leave things out
        subprocess.run(["/usr/bin/ditto", src, dst], check=True, env={"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"})

    def flush(self, root):
        """Have the drive itself write everything, so that pulling the plug now loses nothing."""
        if self.libc.sync_volume_np(os.fsencode(root), ctypes.c_int(0x1 | 0x2)):  # FULLSYNC | WAIT
            raise RuntimeError("could not flush the copy: " + os.strerror(ctypes.get_errno()))

    def flush_file(self, f):
        self.fcntl.fcntl(f, self.fcntl.F_FULLFSYNC)

    def replace(self, src, dst):
        """Put src in the place of dst, and have the drive remember that at once."""
        os.replace(src, dst)
        self._flush_folder(os.path.dirname(dst))

    def rename_new(self, src, dst):
        """Rename that fails if dst exists, instead of silently replacing it, and that lasts."""
        if self.libc.renamex_np(os.fsencode(src), os.fsencode(dst), ctypes.c_uint(0x4)):  # RENAME_EXCL
            e = ctypes.get_errno()
            if e != 45:  # ENOTSUP, for example on exFAT
                raise OSError(e, os.strerror(e), src, None, dst)
            # Claim the name first; then it is our own empty placeholder that gets replaced.
            if stat.S_ISDIR(os.lstat(src).st_mode):
                os.mkdir(dst)
            else:
                os.close(os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            os.rename(src, dst)
        self._flush_folder(os.path.dirname(dst))

    def _flush_folder(self, path):
        fd = os.open(path, os.O_RDONLY)
        try:
            self.fcntl.fcntl(fd, self.fcntl.F_FULLFSYNC)
        except OSError:  # not offered for folders by every file system
            self.flush(path)
        finally:
            os.close(fd)

    def unlink(self, path, kind, mode):
        """Remove one file or link, or one empty folder. Never more."""
        os.rmdir(path) if kind == "d" else os.unlink(path)

    def make_link(self, target, path):
        os.symlink(target, path)


# ======================================================================================
# Windows
# ======================================================================================
WIN_DEVICES = re.compile(r"^(con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?$", re.I)


def win_parse(path):
    """Return (path with backslashes, None), or (path, why it is not one plain absolute path)."""
    if not path or path != path.strip() or any(ord(c) < 32 for c in path):
        return path, "empty path, or stray space / control character: %r" % path
    p = path.replace("/", "\\")
    if p.startswith("\\\\"):
        return p, "network and device paths are not supported: %r" % path
    if not re.match(r"^[A-Za-z]:\\", p):
        return p, "not an absolute path with a drive letter: %r" % path
    if any(c in p for c in '*?"<>|%`') or "$env:" in p.lower() or ":" in p[2:]:
        return p, "contains a wildcard, a variable or a stream; give the one literal path: %r" % path
    p = p[0].upper() + p[1:]
    if len(p) > 3 and p.endswith("\\"):
        p = p[:-1]
    for c in p[3:].split("\\") if len(p) > 3 else []:
        if c in ("", ".", ".."):
            return p, "contains an empty, . or .. part; give the one literal path: %r" % path
        if c[-1] in ". ":
            return p, "a name ends with a dot or a space, which Windows would drop: %r" % path
        if WIN_DEVICES.match(c):
            return p, "contains a reserved device name: %r" % path
    return p, None


class Windows:
    name = "Windows"
    SHARE_ALL = 7
    OPEN_ITSELF = 0x02000000 | 0x00200000  # BACKUP_SEMANTICS (folders too) | OPEN_REPARSE_POINT
    JUNCTION, SYMLINK = 0xA0000003, 0xA000000C
    KEPT_ATTRIBUTES = 0x1 | 0x2 | 0x4 | 0x20 | 0x2000  # read-only hidden system archive not-indexed

    FOLDERS = dict(
        Profile="5E6C858F-0E22-4760-9AFE-EA3317B67173",
        LocalAppData="F1B32785-6FBA-4FCF-9D55-7B8E7F157091",
        RoamingAppData="3EB685DB-65F9-4CF6-A03A-E3EF65729F3D",
        LocalAppDataLow="A520A1A4-1780-4FF6-BD18-167343C5AF16",
        Desktop="B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
        Documents="FDD39AD0-238F-46AF-ADB4-6C85480369C7",
        Downloads="374DE290-123F-4565-9164-39C4925E467B",
        Music="4BD8D571-6D19-48D3-BE97-422220080E43",
        Pictures="33E28130-4E1E-4676-835A-98395C3BC3BB",
        Videos="18989B1D-99B5-455B-841C-AB7C74E4DDFC",
        Public="DFDF76A2-C82A-4D63-906A-5644AC457385",
        UserProfiles="0762D272-C50A-4BB0-A382-697DCD729B80",
        ProgramData="62AB5D82-FDC1-4DC3-A9DD-070D1D495D97",
        ProgramFiles="905E63B6-C1BF-494E-B29C-65B732D3D21A",
        ProgramFilesX86="7C5A40EF-A0FB-4BFC-874A-C0F2E0B9FA8E",
        Windows="F38BF404-1D43-42F2-9305-67DE0B28FC23",
        OneDrive="A52BBA46-E9E1-435F-B3D9-28DAA648C0F6",
    )

    def __init__(self):
        from ctypes import wintypes as w
        self.w = w
        P, S, D, B, H = ctypes.c_void_p, w.LPCWSTR, w.DWORD, w.BOOL, w.HANDLE
        k = self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        a = self.a = ctypes.WinDLL("advapi32", use_last_error=True)
        for lib, name, res, args in (
                (k, "CreateFileW", H, (S, D, D, P, D, D, H)),
                (k, "CloseHandle", B, (H,)),
                (k, "GetFileInformationByHandleEx", B, (H, ctypes.c_int, P, D)),
                (k, "SetFileInformationByHandle", B, (H, ctypes.c_int, P, D)),
                (k, "GetFileInformationByHandle", B, (H, P)),
                (k, "DeviceIoControl", B, (H, D, P, D, P, D, P, P)),
                (k, "GetFinalPathNameByHandleW", D, (H, w.LPWSTR, D, D)),
                (k, "FlushFileBuffers", B, (H,)),
                (k, "ReadFile", B, (H, P, D, P, P)),
                (k, "VirtualAlloc", P, (P, ctypes.c_size_t, D, D)),
                (k, "VirtualFree", B, (P, ctypes.c_size_t, D)),
                (k, "SetFileAttributesW", B, (S, D)),
                (k, "DeleteFileW", B, (S,)),
                (k, "RemoveDirectoryW", B, (S,)),
                (k, "CreateDirectoryW", B, (S, P)),
                (k, "CreateSymbolicLinkW", ctypes.c_ubyte, (S, S, D)),
                (k, "MoveFileExW", B, (S, S, D)),
                (k, "CopyFileExW", B, (S, S, P, P, P, D)),
                (k, "FindFirstStreamW", H, (S, ctypes.c_int, P, D)),
                (k, "FindNextStreamW", B, (H, P)),
                (k, "FindClose", B, (H,)),
                (k, "GetDriveTypeW", w.UINT, (S,)),
                (k, "GetVolumePathNameW", B, (S, w.LPWSTR, D)),
                (k, "GetVolumeInformationW", B, (S, w.LPWSTR, D, P, P, P, w.LPWSTR, D)),
                (k, "OpenProcess", H, (D, B, D)),
                (k, "GetCurrentProcess", H, ()),
                (k, "QueryFullProcessImageNameW", B, (H, D, w.LPWSTR, P)),
                (k, "K32EnumProcesses", B, (P, D, P)),
                (k, "K32EnumProcessModulesEx", B, (H, P, D, P, D)),
                (k, "K32GetModuleFileNameExW", D, (H, H, w.LPWSTR, D)),
                (k, "LocalFree", P, (P,)),
                (a, "OpenProcessToken", B, (H, D, P)),
                (a, "GetTokenInformation", B, (H, ctypes.c_int, P, D, P)),
                (a, "ConvertSidToStringSidW", B, (P, P)),
                (a, "ConvertStringSecurityDescriptorToSecurityDescriptorW", B, (S, D, P, P)),
                (a, "SetFileSecurityW", B, (S, D, P))):
            f = getattr(lib, name)
            f.restype, f.argtypes = res, args
        self.no_handle = ctypes.c_void_p(-1).value
        self._folders()

    def _folders(self):
        shell = ctypes.WinDLL("shell32")
        ole = ctypes.WinDLL("ole32")
        ole.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
        shell.SHGetKnownFolderPath.argtypes = (ctypes.c_void_p, self.w.DWORD, self.w.HANDLE, ctypes.c_void_p)
        import uuid
        got = {}
        for name, guid in self.FOLDERS.items():
            out = ctypes.c_wchar_p()
            raw = ctypes.create_string_buffer(uuid.UUID(guid).bytes_le, 16)
            if shell.SHGetKnownFolderPath(raw, 0x4000, None, ctypes.byref(out)) == 0 and out.value:  # DONT_VERIFY
                got[name] = out.value.rstrip("\\")
                ole.CoTaskMemFree(ctypes.cast(out, ctypes.c_void_p))
        missing = [n for n in ("Profile", "LocalAppData", "RoamingAppData", "UserProfiles", "Windows",
                               "ProgramFiles", "ProgramData") if n not in got]
        if missing:
            die("Windows did not say where these folders are: %s; not guessing" % ", ".join(missing))
        self.home = home = got["Profile"]
        local, roaming = got["LocalAppData"], got["RoamingAppData"]
        docs = got.get("Documents", home + r"\Documents")
        env = [os.environ[n].rstrip("\\") for n in (
            "SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData", "OneDrive",
            "OneDriveConsumer", "OneDriveCommercial") if os.environ.get(n)]
        self.users, self.public = got["UserProfiles"], got.get("Public")
        self.system_drive = got["Windows"][:2].upper()
        # Nothing at, inside, or above these may ever be touched.
        self.protect_tree = [p for p in env if win_parse(p)[1] is None and len(p) > 3] + [
            got[n] for n in ("Windows", "ProgramFiles", "ProgramFilesX86", "ProgramData", "OneDrive") if n in got
        ] + [os.path.join(home, d) for d in (
            ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".config", ".password-store", ".claude", ".agents",
            r".codex\sessions", r".codex\archived_sessions", "OneDrive", "iCloudDrive", "iCloudPhotos",
            "Dropbox", r"Apple\MobileSync")
        ] + [os.path.join(roaming, d) for d in (
            "Microsoft", "Mozilla", "Thunderbird", "gnupg", "Claude", "Signal", r"Apple Computer\MobileSync")
        ] + [os.path.join(local, d) for d in (
            # Packages holds Store apps and often WSL; moving a WSL or Docker disk by hand breaks it.
            "Packages", "wsl", "Docker", r"Microsoft\Credentials", r"Microsoft\Vault", r"Microsoft\Protect",
            r"Microsoft\Windows", r"Microsoft\WindowsApps", r"Microsoft\Outlook", r"Microsoft\OneDrive",
            r"Microsoft\Edge\User Data", r"Google\Chrome\User Data",
            r"BraveSoftware\Brave-Browser\User Data", "Programs")
        ] + [os.path.join(docs, d) for d in ("WeChat Files", "xwechat_files", "Tencent Files", "Outlook Files")
        ] + self._sync_roots()
        # These and everything above them are refused, but items inside are judged on their own.
        self.protect_self = [self.users, home, home + r"\AppData", local, roaming, local + r"\Temp",
                             local + r"\Microsoft"] + [
            got[n] for n in ("LocalAppDataLow", "Desktop", "Documents", "Downloads", "Music", "Pictures",
                             "Videos", "Public") if n in got] + [
            os.path.join(home, d) for d in (".cache", ".cargo", ".rustup", ".nuget", ".gradle", ".codex",
                                            "ntuser.dat")] + [
            os.path.join(got["Public"], d) for d in ("Desktop", "Documents", "Downloads", "Music", "Pictures",
                                                     "Videos", "Libraries") if "Public" in got]
        self.protect_tree = with_targets(self.protect_tree)
        self.protect_self = with_targets(self.protect_self)
        # Only here may something be moved without the user having agreed to that very path.
        self.cache_zones = [os.path.join(local, d) for d in (
            "Temp", "npm-cache", r"pip\cache", r"uv\cache", r"Yarn\Cache", "pnpm-cache", "go-build",
            r"NuGet\v3-cache", "CrashDumps")] + [home + r"\.cache"]

    def _sync_roots(self):
        """Folders that a cloud service keeps in step: removing there removes everywhere."""
        import winreg
        base, found = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\SyncRootManager", []
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as top:
                for i in range(winreg.QueryInfoKey(top)[0]):
                    try:
                        with winreg.OpenKey(top, winreg.EnumKey(top, i) + r"\UserSyncRoots") as roots:
                            for j in range(winreg.QueryInfoKey(roots)[1]):
                                value = winreg.EnumValue(roots, j)[1]
                                if isinstance(value, str) and win_parse(value)[1] is None:
                                    found.append(value.rstrip("\\"))
                    except OSError:
                        continue
        except OSError:
            pass
        for folder in (os.environ.get("LOCALAPPDATA"), os.environ.get("APPDATA")):
            try:  # Dropbox writes down where its folders are
                with open(os.path.join(folder or "", "Dropbox", "info.json"), encoding="utf-8") as f:
                    found += [v["path"] for v in json.load(f).values() if win_parse(v.get("path", ""))[1] is None]
            except (OSError, ValueError, AttributeError):
                continue
        return found

    def unfit(self):
        if os.sep != "\\":
            return "this Python was built for another system (MSYS2 or Cygwin); use one from python.org, winget or uv"
        n = ctypes.c_uint32(0)
        # Inside a Store package Windows quietly shows and writes other folders than the real AppData.
        if self.k.GetCurrentPackageFullName(ctypes.byref(n), None) != 15700:  # APPMODEL_ERROR_NO_PACKAGE
            return ("this Python runs inside a Microsoft Store package, where AppData is redirected. "
                    "Use Python from python.org, winget or uv, started from a normal terminal")
        if struct.unpack("I", self._token(20)[:4])[0]:  # TokenElevation
            return "never run this as administrator; \"access denied\" is the last safety net"
        return None

    def _token(self, what):
        h, need = self.w.HANDLE(), self.w.DWORD()
        if not self.a.OpenProcessToken(self.k.GetCurrentProcess(), 0x8, ctypes.byref(h)):
            raise self.error()
        try:
            self.a.GetTokenInformation(h, what, None, 0, ctypes.byref(need))
            buf = ctypes.create_string_buffer(need.value or 64)
            if not self.a.GetTokenInformation(h, what, buf, len(buf), ctypes.byref(need)):
                raise self.error()
            self._keep = buf  # a SID inside points back into this buffer
            return buf.raw
        finally:
            self.k.CloseHandle(h)

    def _my_sid(self):
        raw, text = self._token(1), ctypes.c_wchar_p()  # TokenUser: a pointer to the SID comes first
        sid = struct.unpack_from("P", raw)[0]
        if not self.a.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            raise self.error()
        try:
            return text.value
        finally:
            self.k.LocalFree(ctypes.cast(text, ctypes.c_void_p))

    # ----- paths -----
    def x(self, path):
        """The form to hand to the system: no length limit, and no silent rewriting of names."""
        return path if path.startswith("\\\\?\\") else "\\\\?\\" + path

    def parse(self, path):
        return win_parse(path)

    def too_high(self, path):
        return len(path) <= 3 or ("\\" not in path[3:] and path[:2].upper() == self.system_drive)

    def foreign(self, path):
        first = path[3:].split("\\")[0].casefold()
        if first in ("system volume information", "$recycle.bin", "recovery", "boot", "efi", "windows.old",
                     "$winreagent", "$windows.~bt", "$windows.~ws", "program files", "program files (x86)",
                     "programdata", "windows"):
            return "a system folder: " + path
        if inside(path, self.users) and not inside(path, self.home) and not (self.public and inside(path, self.public)):
            return "another user's folder"
        return None

    def same(self, a, b):
        return a.casefold() == b.casefold()

    def key(self, rel):
        return rel

    def error(self, path=None, code=None):
        code = code or ctypes.get_last_error()
        return OSError(None, ctypes.FormatError(code).strip(), path, code)

    def open(self, path, access, share, flags):
        h = self.k.CreateFileW(self.x(path), access, share, None, 3, flags, None)  # OPEN_EXISTING
        if h is None or h == self.no_handle:
            raise self.error(path)
        return h

    def real(self, path):
        """The one true spelling, with links, short names, subst and network drives resolved."""
        h = self.open(path, 0, self.SHARE_ALL, 0x02000000)
        try:
            buf = ctypes.create_unicode_buffer(32768)
            n = self.k.GetFinalPathNameByHandleW(h, buf, 32768, 0)
            if not n or n >= 32768:
                raise self.error(path)
            out = buf.value
        finally:
            self.k.CloseHandle(h)
        return out[4:] if out.startswith("\\\\?\\") and not out.startswith("\\\\?\\UNC\\") else out

    def is_volume(self, path):
        buf = ctypes.create_unicode_buffer(32768)
        if not self.k.GetVolumePathNameW(self.x(path), buf, 32768):
            raise self.error(path)
        top = buf.value[4:] if buf.value.startswith("\\\\?\\") else buf.value
        return self.same(top.rstrip("\\"), path.rstrip("\\"))

    # ----- looking -----
    def entry(self, path):
        h = self.open(path, 0x80, self.SHARE_ALL, self.OPEN_ITSELF)  # FILE_READ_ATTRIBUTES
        try:
            def info(cls, size):
                buf = ctypes.create_string_buffer(size)
                if not self.k.GetFileInformationByHandleEx(h, cls, buf, size):
                    raise self.error(path)
                return buf.raw
            _, _, written, _, attrs = struct.unpack("<qqqqI4x", info(0, 40))  # FileBasicInfo
            alloc, size, nlink, _, isdir = struct.unpack("<qqIBB2x", info(1, 24))  # FileStandardInfo
            try:
                raw = info(18, 24)  # FileIdInfo, 128 bit, also right on ReFS
                dev, num = struct.unpack("<Q", raw[:8])[0], raw[8:]
            except OSError:  # not offered by FAT and exFAT
                old = ctypes.create_string_buffer(52)
                if not self.k.GetFileInformationByHandle(h, old):
                    raise self.error(path)
                dev = struct.unpack_from("<I", old.raw, 28)[0]
                num = old.raw[44:52]
            tag = struct.unpack("<II", info(9, 8))[1] if attrs & 0x400 else 0  # FileAttributeTagInfo
        finally:
            self.k.CloseHandle(h)
        kind, bad = "d" if isdir else "f", None
        if attrs & 0x400:
            kind = "l" if tag in (self.JUNCTION, self.SYMLINK) else "x"
        if attrs & (0x400000 | 0x1000):  # RECALL_ON_DATA_ACCESS, OFFLINE
            bad = "has its content in the cloud, not on this disk"
        elif kind == "x":
            bad = "is something only a special driver understands (reparse tag 0x%08X)" % tag
        elif attrs & 0x4000:
            bad = "is encrypted by Windows (EFS), so a copy could lose the encryption or the key"
        elif kind == "l" and tag == self.JUNCTION and self._reparse(path)[1].lower().startswith("\\??\\volume{"):
            bad = "is a mounted volume"
        return Entry(kind=kind, size=size if kind == "f" else 0, alloc=alloc if kind == "f" else 0,
                     mtime_ns=(written - 116444736000000000) * 100, ident=(dev, num), nlink=nlink, dev=dev,
                     mode=attrs & self.KEPT_ATTRIBUTES, bad=bad)

    def own_size(self, path, fallback):
        return fallback

    def _reparse(self, path):
        """Return (raw data, target as stored, relative?, junction?)."""
        h = self.open(path, 0x80, self.SHARE_ALL, self.OPEN_ITSELF)
        try:
            buf, n = ctypes.create_string_buffer(16384), self.w.DWORD()
            if not self.k.DeviceIoControl(h, 0x900A8, None, 0, buf, 16384, ctypes.byref(n), None):
                raise self.error(path)  # FSCTL_GET_REPARSE_POINT
        finally:
            self.k.CloseHandle(h)
        raw = buf.raw[:n.value]
        tag, _, _, off, length = struct.unpack_from("<IHHHH", raw)
        if tag not in (self.JUNCTION, self.SYMLINK):
            raise OSError("not a link: " + path)
        start = (16 if tag == self.JUNCTION else 20) + off
        relative = tag == self.SYMLINK and struct.unpack_from("<I", raw, 16)[0] & 1
        return raw, raw[start:start + length].decode("utf-16-le", "surrogatepass"), bool(relative), tag == self.JUNCTION

    def link(self, path):
        _, target, relative, junction = self._reparse(path)
        return ["junction" if junction else "symlink", target, relative]

    def link_target(self, path):
        target = self._reparse(path)[1]
        return target[4:] if target.startswith("\\??\\") else target

    def streams(self, path):
        """Names of the alternate data streams, such as the mark that a file came from the internet."""
        buf, out = ctypes.create_string_buffer(8 + 296 * 2), []
        h = self.k.FindFirstStreamW(self.x(path), 0, buf, 0)
        if h is None or h == self.no_handle:
            code = ctypes.get_last_error()
            if code in (38, 87, 1, 50):  # none, or a file system without streams
                return out
            raise self.error(path, code)
        try:
            while True:
                name = buf.raw[8:].decode("utf-16-le", "surrogatepass").split("\0", 1)[0]
                if name and not name.startswith("::"):
                    out.append(name)
                if not self.k.FindNextStreamW(h, buf):
                    code = ctypes.get_last_error()
                    if code != 38:
                        raise self.error(path, code)
                    return sorted(out)
        finally:
            self.k.FindClose(h)

    def _hash(self, path):
        """SHA-256 read past the system's cache, so that it tells what is really on the disk."""
        size = 4 << 20
        mem = self.k.VirtualAlloc(None, size, 0x3000, 0x4)  # page-aligned, as unbuffered reads need
        if not mem:
            raise self.error(path)
        try:
            h = self.open(path, 0x80000000, self.SHARE_ALL, 0x20000000 | 0x08000000 | self.OPEN_ITSELF)
            try:
                digest, n, view = hashlib.sha256(), self.w.DWORD(), (ctypes.c_char * size).from_address(mem)
                while True:
                    if not self.k.ReadFile(h, mem, size, ctypes.byref(n), None):
                        if ctypes.get_last_error() == 38:  # end of file
                            break
                        raise self.error(path)
                    if not n.value:
                        break
                    digest.update(memoryview(view)[:n.value])
                return digest.hexdigest()
            finally:
                self.k.CloseHandle(h)
        finally:
            self.k.VirtualFree(mem, 0, 0x8000)

    def digest(self, path):
        return " ".join([self._hash(path)] + ["%s=%s" % (s, self._hash(path + s)) for s in self.streams(path)])

    def folder_extra(self, path):
        return ["%s=%s" % (s, self._hash(path + s)) for s in self.streams(path)]

    def snapshot(self):
        """Programs and libraries that are running now. Open files are found one by one later."""
        rows, pids, n = [], (self.w.DWORD * 65536)(), self.w.DWORD()
        if not self.k.K32EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(n)):
            die("could not list running programs; not guessing")
        buf = ctypes.create_unicode_buffer(32768)
        for pid in pids[:n.value // 4]:
            h = self.k.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
            if not h:
                continue
            size = self.w.DWORD(32768)
            ok = self.k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
            image = buf.value if ok else ""
            self.k.CloseHandle(h)
            who = "%s(pid %d)" % (image.rsplit("\\", 1)[-1] or "?", pid)
            if image:
                rows.append((image, who))
            h = self.k.OpenProcess(0x0410, False, pid)  # QUERY_INFORMATION | VM_READ
            if not h:
                continue
            mods, need = (self.w.HMODULE * 4096)(), self.w.DWORD()
            if self.k.K32EnumProcessModulesEx(h, mods, ctypes.sizeof(mods), ctypes.byref(need), 3):
                for m in mods[:min(4096, need.value // ctypes.sizeof(self.w.HMODULE))]:
                    if self.k.K32GetModuleFileNameExW(h, m, buf, 32768):
                        rows.append((buf.value, who))
            self.k.CloseHandle(h)
        if not rows:
            die("the list of running programs is empty; not guessing")
        return rows

    def _who(self, path):
        """Ask the Restart Manager which program holds a file. Only for a better message."""
        try:
            rm, w = ctypes.WinDLL("rstrtmgr"), self.w
            session, key = w.DWORD(), ctypes.create_unicode_buffer(33)
            if rm.RmStartSession(ctypes.byref(session), 0, key):
                return ""
            try:
                files = (w.LPCWSTR * 1)(path)
                if rm.RmRegisterResources(session, 1, files, 0, None, 0, None):
                    return ""
                size = 12 + 256 * 2 + 64 * 2 + 16  # RM_PROCESS_INFO
                buf = ctypes.create_string_buffer(size * 16)
                need, have, why = w.UINT(), w.UINT(16), w.DWORD()
                if rm.RmGetList(session, ctypes.byref(need), ctypes.byref(have), buf, ctypes.byref(why)):
                    return ""
                names = []
                for i in range(have.value):
                    rec = buf.raw[i * size:(i + 1) * size]
                    app = rec[12:12 + 512].decode("utf-16-le", "replace").split("\0", 1)[0]
                    names.append("%s(pid %d)" % (app, struct.unpack_from("<I", rec)[0]))
                return " by " + ", ".join(names) if names else ""
            finally:
                rm.RmEndSession(session)
        except (OSError, AttributeError):
            return ""

    def obstacles(self, root, snap, alone=False, was=None):
        """What keeps root from being moved now.

        Asks for the right to delete every item, the way a removal would, without hindering other
        programs. alone: nothing can reach it by name any more, so insist on being the only one.
        """
        users = sorted({who for f, who in snap if inside(f, root) or (was and inside(f, was))})
        if users:
            return ["in use right now by: " + ", ".join(users[:8])]
        out = []
        for p, e in walk(root):
            try:
                self.k.CloseHandle(self.open(p, 0x10000, 0 if alone else self.SHARE_ALL, self.OPEN_ITSELF))
            except OSError as err:
                if err.winerror == 32:  # ERROR_SHARING_VIOLATION
                    out.append("in use right now%s: %s" % (self._who(p) if e.kind == "f" else "", p))
                elif err.winerror == 5:
                    out.append("no permission to remove it: " + p)
                else:
                    raise
                if len(out) >= 5:
                    break
        return out

    # ----- doing -----
    def _volume(self, path):
        top = ctypes.create_unicode_buffer(32768)
        if not self.k.GetVolumePathNameW(self.x(path), top, 32768):
            raise self.error(path)
        flags, fs, label = self.w.DWORD(), ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(300)
        if not self.k.GetVolumeInformationW(top.value, label, 300, None, None, ctypes.byref(flags), fs, 64):
            raise self.error(path)
        return top.value, flags.value, fs.value, label.value

    def companion(self, path, names):
        return False

    def same_space(self, a, b):
        return False

    def unfit_target(self, folder):
        top, flags, fs, label = self._volume(folder)
        if self.k.GetDriveTypeW(top) not in (2, 3) or "google drive" in label.lower():  # removable, fixed
            return "the destination must be a disk of this computer, not a network or optical drive"
        if not flags & 0x8:  # FILE_PERSISTENT_ACLS
            print("note: %s has no file permissions, so anyone with access to that disk can read the copy" % fs)
        return None

    def make_private(self, path):
        """Readable by this user, administrators and the system only, like a user folder."""
        if not self._volume(path)[1] & 0x8:
            return
        sd = ctypes.c_void_p()
        text = "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;%s)" % self._my_sid()
        if not self.a.ConvertStringSecurityDescriptorToSecurityDescriptorW(text, 1, ctypes.byref(sd), None):
            raise self.error(path)
        try:
            if not self.a.SetFileSecurityW(self.x(path), 0x80000004, sd):  # protected DACL
                raise self.error(path)
        finally:
            self.k.LocalFree(sd)

    def copy(self, src, dst, private=True):
        folders = []
        for p, e in walk(src):
            t = dst + p[len(src):]
            if e.kind == "d":
                if not self.k.CreateDirectoryW(self.x(t), None):
                    raise self.error(t)
                if p == src and private:
                    self.make_private(t)  # what is created below inherits this
                for s in self.streams(p):
                    with open(self.x(p) + s, "rb") as f, open(self.x(t) + s, "wb") as g:
                        shutil.copyfileobj(f, g)
                folders.append((p, t))
            elif e.kind == "l":
                self._copy_link(p, t)
            elif e.kind == "f":
                # FAIL_IF_EXISTS | COPY_SYMLINK: never replace, never follow
                if not self.k.CopyFileExW(self.x(p), self.x(t), None, None, None, 0x1 | 0x800):
                    raise self.error(p)
                if p == src and private:
                    self.make_private(t)
            else:
                raise RuntimeError("cannot copy " + p)
        for p, t in reversed(folders):  # the times of a folder change while it is being filled
            self._copy_basics(p, t)

    def _copy_basics(self, src, dst):
        buf = ctypes.create_string_buffer(40)
        h = self.open(src, 0x80, self.SHARE_ALL, self.OPEN_ITSELF)
        try:
            if not self.k.GetFileInformationByHandleEx(h, 0, buf, 40):
                raise self.error(src)
        finally:
            self.k.CloseHandle(h)
        made, read, written, _, attrs = struct.unpack("<qqqqI4x", buf.raw)
        new = struct.pack("<qqqqI4x", made, read, written, 0, (attrs & self.KEPT_ATTRIBUTES) or 0x80)
        h = self.open(dst, 0x100, self.SHARE_ALL, self.OPEN_ITSELF)  # FILE_WRITE_ATTRIBUTES
        try:
            if not self.k.SetFileInformationByHandle(h, 0, new, 40):
                raise self.error(dst)
        finally:
            self.k.CloseHandle(h)

    def _copy_link(self, src, dst):
        raw, target, relative, junction = self._reparse(src)
        if junction:
            self._set_junction(dst, raw)
            return
        h = self.open(src, 0x80, self.SHARE_ALL, self.OPEN_ITSELF)
        try:
            std = ctypes.create_string_buffer(24)
            if not self.k.GetFileInformationByHandleEx(h, 1, std, 24):
                raise self.error(src)
        finally:
            self.k.CloseHandle(h)
        plain = target if relative or not target.startswith("\\??\\") else target[4:]
        self._symlink(plain, dst, std.raw[21] != 0)

    def _symlink(self, target, path, folder):
        # 0x2: allowed without administrator rights when Developer Mode is on
        if not self.k.CreateSymbolicLinkW(self.x(path), target, (1 if folder else 0) | 0x2):
            if ctypes.get_last_error() == 1314:
                raise RuntimeError("Windows only lets administrators create symbolic links unless Developer "
                                   "Mode is on: " + path)
            raise self.error(path)

    def _set_junction(self, path, raw):
        if not self.k.CreateDirectoryW(self.x(path), None):
            raise self.error(path)
        h = self.open(path, 0x40000000, self.SHARE_ALL, self.OPEN_ITSELF)
        try:
            n = self.w.DWORD()
            if not self.k.DeviceIoControl(h, 0x900A4, raw, len(raw), None, 0, ctypes.byref(n), None):
                raise self.error(path)  # FSCTL_SET_REPARSE_POINT
        finally:
            self.k.CloseHandle(h)

    def flush(self, root):
        """Have the drive itself write every copied file, so that pulling the plug loses nothing."""
        def one(item):
            p, e = item
            readonly = e.kind == "f" and e.mode & 0x1
            if readonly and not self.k.SetFileAttributesW(self.x(p), (e.mode & ~0x1) or 0x80):
                raise self.error(p)
            try:
                h = self.open(p, 0x40000000, self.SHARE_ALL, self.OPEN_ITSELF)  # GENERIC_WRITE
                try:
                    if not self.k.FlushFileBuffers(h) and e.kind == "f":
                        raise self.error(p)
                finally:
                    self.k.CloseHandle(h)
            finally:
                if readonly and not self.k.SetFileAttributesW(self.x(p), e.mode):
                    raise self.error(p)
        with ThreadPoolExecutor(8) as pool:
            for _ in pool.map(one, [i for i in walk(root) if i[1].kind in "fd"]):
                pass

    def flush_file(self, f):
        os.fsync(f.fileno())

    def replace(self, src, dst):
        """Put src in the place of dst, and have the drive remember that at once."""
        # REPLACE_EXISTING | WRITE_THROUGH
        self._patiently(lambda: self.k.MoveFileExW(self.x(src), self.x(dst), 0x1 | 0x8), dst)

    def _patiently(self, call, path):
        """Virus scanners and the search index hold files for a moment; wait for them a little."""
        for pause in (0.05, 0.1, 0.2, 0.4, 0.8, 1.5, 2.5, None):
            if call():
                return
            code = ctypes.get_last_error()
            if code not in (5, 32, 145) or pause is None:  # denied, shared, not empty yet
                raise self.error(path, code)
            time.sleep(pause)

    def rename_new(self, src, dst):
        """Rename on the same volume that fails if dst exists or anything inside src is open."""
        self._patiently(lambda: self.k.MoveFileExW(self.x(src), self.x(dst), 0x8), src)  # WRITE_THROUGH

    def unlink(self, path, kind, mode):
        """Remove one file or link, or one empty folder. Never more, and never what a link points to."""
        def newer():  # since Windows 10 1809: also for read-only files, without changing them first
            h = self.open(path, 0x10000, self.SHARE_ALL, self.OPEN_ITSELF)  # DELETE
            try:
                flags = struct.pack("<I", 0x1 | 0x2 | 0x10)  # DELETE | POSIX_SEMANTICS | IGNORE_READONLY
                return self.k.SetFileInformationByHandle(h, 21, flags, 4)  # FileDispositionInfoEx
            finally:
                code = ctypes.get_last_error()
                self.k.CloseHandle(h)
                ctypes.set_last_error(code)
        try:
            self._patiently(newer, path)
            return
        except OSError as e:
            if e.winerror not in (1, 50, 87):  # not offered by this Windows or file system
                raise
        if mode & 0x1 and not self.k.SetFileAttributesW(self.x(path), 0x80):
            raise self.error(path)
        folder = kind == "d" or (kind == "l" and os.lstat(self.x(path)).st_file_attributes & 0x10)
        call = self.k.RemoveDirectoryW if folder else self.k.DeleteFileW
        self._patiently(lambda: call(self.x(path)), path)

    def make_link(self, target, path):
        """Leave a junction for a folder (needs no special rights), a symbolic link for a file."""
        if self.entry(target).kind != "d":
            self._symlink(target, path, False)
            return
        sub, shown = ("\\??\\" + target).encode("utf-16-le"), target.encode("utf-16-le")
        body = struct.pack("<HHHH", 0, len(sub), len(sub) + 2, len(shown)) + sub + b"\0\0" + shown + b"\0\0"
        self._set_junction(path, struct.pack("<IHH", self.JUNCTION, len(body), 0) + body)


# ======================================================================================
# Shared by both systems
# ======================================================================================
if sys.platform == "darwin":
    OS = Mac()
elif sys.platform == "win32":
    for _s in (sys.stdout, sys.stderr):  # agents read UTF-8, whatever the system's code page is
        if _s is not None and not _s.isatty():
            _s.reconfigure(encoding="utf-8", errors="backslashreplace")
    OS = Windows()
else:
    sys.exit("safeclean supports macOS and Windows only")


def exists(path):
    return os.path.lexists(OS.x(path))


def is_folder(path):
    try:
        return OS.entry(path).kind == "d"
    except OSError:
        return False


def is_link(path):
    try:
        return OS.entry(path).kind == "l"
    except OSError:
        return False


def shorten(paths, most=50):
    return "%s%s" % (paths[:most], " and %d more" % (len(paths) - most) if len(paths) > most else "")


def walk(root, skipped=None):
    """Yield (path, Entry) for root and everything below. Never follows links.

    Errors raise, unless a list is given to collect what could not be read.
    """
    try:
        e = OS.entry(root)
        names = []
        if e.kind == "d":
            with os.scandir(OS.x(root)) as it:
                names = sorted(i.name for i in it)
    except OSError:
        if skipped is None:
            raise
        skipped.append(root)
        return
    yield root, e
    for n in names:
        yield from walk(os.path.join(root, n), skipped)


def measure(root, skipped=None):
    logical = files = newest = 0
    newest_path, unique = root, {}
    for p, e in walk(root, skipped):
        if e.mtime_ns > newest:
            newest, newest_path = e.mtime_ns, p
        if e.kind == "f":
            files += 1
            logical += e.size
            seen = unique.setdefault(e.ident, [0, e.nlink, e.alloc, p])
            seen[0] += 1
    alloc = sum(u[2] for u in unique.values())
    # A file that also has a name elsewhere (hard link) frees nothing when removed here.
    own = sum(OS.own_size(p, size) for n, links, size, p in unique.values() if n >= links)
    return dict(alloc=alloc, own=own, logical=logical, files=files, newest=newest / 1e9,
                newest_path=newest_path)


def cloud_part(path):
    """The part of a path that looks like the folder of a cloud service, or None."""
    for base in [OS.home] + ([path[:3]] if OS.name == "Windows" else ["/".join(path.split("/")[:3])]):
        if inside(path, base):
            first = path[len(base):].strip(os.sep).split(os.sep)[0]
            if CLOUD.match(first):
                return first
    return None


def check(path, snap):
    """Return (path, hard, ask, info). hard = never allowed. ask = needs the user's explicit yes."""
    hard, ask = [], []
    path, why = OS.parse(path)
    if why:
        return path, [why], ask, {}
    if not exists(path):
        return path, ["does not exist: %r" % path], ask, {}
    try:
        if is_link(path):
            return path, ["is a symbolic link or junction -> %s" % OS.link_target(path)], ask, {}
        real = OS.real(path)
        if not OS.same(real, path):
            return path, ["reached through a link or another spelling; the real path is %r" % real], ask, {}
        if OS.is_volume(path):
            return path, ["is a mount point (a whole volume)"], ask, {}
    except OSError as e:
        return path, ["cannot look at it, so cannot judge it: %s" % e], ask, {}
    for p in OS.protect_tree:
        if inside(path, p) or inside(p, path):
            hard.append("protected location: " + p)
    for p in OS.protect_self:
        if inside(p, path):
            hard.append("is, or contains, the protected folder " + p)
    if OS.foreign(path):
        hard.append("protected location: " + OS.foreign(path))
    if OS.too_high(path):
        hard.append("too close to the root of the disk")
    if cloud_part(path):
        hard.append("%r looks like a cloud folder: what is removed there is removed everywhere" % cloud_part(path))
    parts = path.split(os.sep)
    for part in parts[:-1]:
        if part.casefold().endswith(PRECIOUS):
            hard.append("a part of the media library or backup %r" % part)
    if hard:
        return path, hard, ask, {}
    if ".git" in [p.casefold() for p in parts[:-1]]:
        ask.append(("git", "a part of a git repository's history; without it the repository is broken"))

    if not any(inside(path, z) for z in OS.cache_zones):
        ask.append(("location", "not a known cache or temporary folder, so it may be the only copy"))

    git, sens = [], []
    try:
        dev = OS.entry(path).dev
        for p, e in walk(path):
            name = os.path.basename(p)
            if e.dev != dev:
                hard.append("another volume is mounted inside: " + p)
            elif e.bad:
                hard.append("%s: %s" % (e.bad, p))
            elif name.casefold().endswith(PRECIOUS):
                hard.append("holds a media library or a backup: " + p)
            if hard:
                break
            if name == ".git":
                git.append(p)
            elif SENSITIVE.match(name):
                sens.append(p)
    except OSError as e:
        hard.append("cannot read all of it, so cannot judge it: %s" % e)
    if git:
        ask.append(("git", "%d git repositories (work may be unpushed): %s" % (len(git), shorten(git))))
    if sens:
        ask.append(("sensitive", "%d licence / key / credential files: %s" % (len(sens), shorten(sens))))
    if hard:
        return path, hard, ask, {}

    try:
        info = measure(path)
        hard += OS.obstacles(path, snap)
    except OSError as e:
        return path, ["it changed while being looked at: %s" % e], ask, {}
    age = (time.time() - info["newest"]) / 3600
    if age < RECENT_HOURS:
        ask.append(("recent", "changed %.1f h ago: %s" % (age, info["newest_path"])))
    return path, hard, ask, info


def judge(paths, acks):
    """Print a verdict for every path. Returns the items and whether anything stands in the way."""
    norm = [OS.parse(p)[0] for p in paths]
    for i, p in enumerate(norm):
        for q in norm[i + 1:]:
            if p and q and (inside(p, q) or inside(q, p)):
                die("these overlap: %r and %r" % (p, q))
    agreed = {}
    for a in acks:
        code, _, where = a.partition("=")
        if code not in ACKS:
            die("unknown --ack %r; it is one of %s" % (code, ", ".join(ACKS)))
        if not where and len(paths) > 1:
            die("with several paths say which one the user agreed to: --ack \"%s=/full/path\"" % code)
        where = OS.parse(where)[0] if where else norm[0]
        if where not in norm:
            die("--ack names %r, which is not one of the paths" % where)
        agreed.setdefault(where, set()).add(code)
    snap, items, bad = OS.snapshot(), [], False
    for given in paths:
        p, hard, ask, info = check(given, snap)
        acks = agreed.get(p, ())
        todo = [a for a in ask if a[0] not in acks]
        print("[%s] %s" % ("BLOCKED" if hard else "ASK USER" if todo else "OK", p))
        if info:
            print("    %s on disk, %s really its own, %d files, last change %s" % (
                gib(info["alloc"]), gib(info["own"]), info["files"],
                time.strftime("%Y-%m-%d %H:%M", time.localtime(info["newest"]))))
            if info["own"] < info["alloc"] * 0.5:
                print("    note: mostly data shared with other files, removing it frees little")
        for h in hard:
            print("    never: " + h)
        for code, why in ask:
            print("    %s: %s%s" % (code, why, "  (acknowledged)" if code in acks else ""))
        bad = bad or bool(hard or todo)
        items.append((p, info))
    return items, bad


# ---------- copy, compare, remove ----------
def fingerprint(root):
    """Cheap identity of a tree: changes if anything is written, added, replaced or removed.

    Also raises if by now it holds something that must not be moved.
    """
    out = []
    for p, e in walk(root):
        if e.bad or (out and e.dev != dev):
            raise RuntimeError("%s: %s" % (e.bad or "another volume is mounted inside", p))
        dev = e.dev
        out.append((p[len(root):], e.kind, e.mode, e.size, e.mtime_ns, e.ident))
    return out


def contents(root):
    """Everything in a tree, with the SHA-256 of every file."""
    out = {}
    with ThreadPoolExecutor(4) as pool:
        for p, e in walk(root):
            if os.path.basename(p).startswith("._") and OS.companion(p, os.listdir(os.path.dirname(p))):
                continue  # its neighbour's attributes, which are compared with the neighbour
            rel = OS.key(p[len(root):].lstrip(os.sep) or ".")
            if rel in out:
                raise RuntimeError("two names that differ only in their encoding: " + rel)
            if e.kind == "f":
                out[rel] = ["f", e.size, pool.submit(OS.digest, p)]
            elif e.kind == "l":
                out[rel] = ["l"] + OS.link(p)
            elif e.kind == "d":
                out[rel] = ["d"] + OS.folder_extra(p)
            else:
                raise RuntimeError("neither file, folder nor link: " + p)
        for v in out.values():
            if v[0] == "f":
                v[2] = v[2].result()
    return out


def make_folders(path):
    os.makedirs(OS.x(path), exist_ok=True)


def temp_name(path, what):
    return os.path.join(os.path.dirname(path), ".safeclean-%s-%d-%d" % (what, os.getpid(), time.time_ns()))


def copy_aside(src, dst, private=True):
    """Copy, flush, compare byte for byte, all under a temporary name beside dst.

    Returns (temporary path, fingerprint of src, contents). Raises on any doubt.
    """
    if exists(dst):
        raise RuntimeError("target already exists: " + dst)
    make_folders(os.path.dirname(dst))
    tmp = temp_name(dst, "copying")
    try:
        before = fingerprint(src)
        OS.copy(src, tmp, private)
        OS.flush(tmp)
        a, b = contents(src), contents(tmp)
        if a != b:
            diff = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
            raise RuntimeError("copy differs from the original in %d items, e.g. %s" % (len(diff), diff[:3]))
        if fingerprint(src) != before:
            raise RuntimeError("the original changed while it was being copied")
    except Exception as e:
        raise RuntimeError("%s%s" % (e, "; the unfinished copy is " + tmp if exists(tmp) else ""))
    return tmp, before, a


def copy_verified(src, dst):
    """The same, and only then give the copy its name. Never replaces anything."""
    tmp, before, listing = copy_aside(src, dst)
    OS.rename_new(tmp, dst)
    return before, listing


def save_json(path, data):
    try:
        raw = json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")
    except UnicodeEncodeError:  # a Windows name that is not valid text
        raw = json.dumps(data, indent=1).encode("ascii")
    tmp = path + ".tmp"
    with open(OS.x(tmp), "wb") as f:
        f.write(raw)
        f.flush()
        OS.flush_file(f)
    OS.replace(tmp, path)


def load_json(path):
    with open(OS.x(path), encoding="utf-8") as f:
        return json.load(f)


def remove_original(path, before, note=lambda aside: None):
    """Only ever called for a path whose verified copy exists.

    The original is first renamed, so that no program can still reach it by name, and looked at
    once more. If anything changed meanwhile it gets its name back and stays. Removed is only what
    was copied: an item that turns up later makes the last step fail and survives.
    """
    if fingerprint(path) != before:
        raise RuntimeError("the original changed after it was copied")
    stop = OS.obstacles(path, OS.snapshot())
    if stop:
        raise RuntimeError(stop[0])
    aside = temp_name(path, "removing")
    note(aside)
    OS.rename_new(path, aside)
    problem = None
    try:
        stop = OS.obstacles(aside, OS.snapshot(), alone=True, was=path)
        if stop:
            problem = "at the last moment: " + stop[0]
        elif fingerprint(aside) != before:
            problem = "the original changed at the last moment"
    except BaseException as e:
        problem = "the last check failed: %s" % e
    if problem:
        try:
            OS.rename_new(aside, path)
        except OSError as e:
            problem += "; it is complete but now named %s (%s)" % (aside, e)
        raise RuntimeError(problem)
    try:
        for rel, kind, mode, _, _, _ in reversed(before):
            try:
                OS.unlink(aside + rel, kind, mode)
            except FileNotFoundError:  # on exFAT the attributes of a file go along with it
                pass
    except OSError as e:
        raise RuntimeError("the copy is complete and verified, but part of the original could not "
                           "be removed: %s (leftover: %s)" % (e, aside))


def plain_target(path, what):
    """The path in normal form and the folder whose volume it is on (itself, if it exists)."""
    path, why = OS.parse(path)
    if why:
        die("%s: %s" % (what, why))
    if is_link(path):
        die(what + " must not be a link")
    base = path if is_folder(path) else os.path.dirname(path)
    if not is_folder(base) or not OS.same(OS.real(base).rstrip(os.sep), base.rstrip(os.sep)):
        die(what + " must lie in an existing folder that is not reached through a link")
    return path, base


def cmd_move(a, exact=None):
    dest, base = plain_target(a.dest, "the destination")
    why = OS.unfit_target(base)
    if why:
        die(why)
    items, bad = judge(a.paths, a.ack)
    if bad:
        die("nothing was changed. Settle every BLOCKED / ASK USER line first")
    ddev = OS.entry(base).dev
    for p, _ in items:
        if OS.entry(p).dev == ddev:
            die("same volume as %r: moving it there would free nothing" % p)
        if OS.same_space(p, base):
            die("that volume shares its free space with the one of %r: moving it there would free nothing" % p)
        if inside(dest, p):
            die("the destination lies inside %r" % p)
    for z in OS.cache_zones:
        if inside(exact or dest, z) and exists(z) and OS.entry(z).dev == ddev:
            die("the system clears %r by itself, so nothing is safe there" % z)
    need = sum(max(i["alloc"], i["logical"]) for _, i in items)
    free = shutil.disk_usage(OS.x(base)).free
    if free < need * 1.05 + KEEP_FREE:
        die("not enough room at the destination: need %s, free %s" % (gib(need), gib(free)))
    if exact:
        exact, ebase = plain_target(exact, "--to")
        if exists(exact):
            die("%r already exists; it will not be overwritten" % exact)
        if OS.entry(ebase).dev != ddev or inside(exact, dest):
            die("--to must be on the same volume as --manifest-dir, outside it")
    print("total %s -> %s" % (gib(need), exact or dest))
    if not a.apply:
        print("DRY RUN: nothing was changed. Add --apply to do it.")
        return
    make_folders(dest)
    now, extra = datetime.datetime.now().strftime("%Y%m%d-%H%M%S"), 0
    while True:
        batch = os.path.join(dest, now + ("-%d" % extra if extra else ""))
        try:
            os.mkdir(OS.x(batch))
            break
        except FileExistsError:
            extra += 1
    if OS.entry(batch).dev != ddev:
        die("the destination disk went away; nothing was moved")
    OS.make_private(batch)
    mf = os.path.join(batch, "manifest.json")
    man = dict(tool="safeclean", version=2, system=OS.name, created=time.strftime("%Y-%m-%d %H:%M:%S"),
               reason=a.reason, items=[])
    save_json(mf, man)
    failed = 0
    for n, (p, info) in enumerate(items, 1):
        sub = os.path.join(batch, "%03d" % n)
        os.mkdir(OS.x(sub))
        stored = exact or os.path.join(sub, os.path.basename(p))
        rec = dict(n=n, kind="relocated" if exact else "quarantined", original=p, stored=stored,
                   bytes=info["alloc"], size=info["logical"], files=info["files"], state="copying")
        man["items"].append(rec)
        save_json(mf, man)

        def note(aside):
            rec["original_while_removing"] = aside
            save_json(mf, man)
        try:
            if getattr(a, "link", False):  # find out now whether a link can be made at all
                probe = os.path.join(sub, "link-test")
                OS.make_link(p, probe)
                OS.unlink(probe, "l", 0)
            before, listing = copy_verified(p, stored)
            save_json(os.path.join(sub, "sha256.json"), listing)
            rec["state"] = "copy verified, removing the original"
            save_json(mf, man)
            remove_original(p, before, note)
            rec["state"] = "moved"
            print("moved   %s  %s" % (gib(info["alloc"]), p))
            if getattr(a, "link", False):
                OS.make_link(stored, p)
                rec["link"] = True
                print("linked  %s -> %s" % (p, stored))
        except Exception as e:
            failed += 1
            rec["state"] += " / stopped: %s" % e
            print("STOPPED %s  (%s)" % (p, e), file=sys.stderr)
        try:
            save_json(mf, man)
        except OSError as e:
            print("STOPPED the manifest cannot be written any more, is the disk still connected? (%s)\n"
                  "        Last state of %s: %s" % (e, p, rec["state"]), file=sys.stderr)
            sys.exit(1)
    print("manifest: " + mf)
    sys.exit(1 if failed else 0)


def without_attributes(listing):
    """What manifests recorded before version 2."""
    return {k: ["f", v[1], v[2].split(" ")[0]] if v[0] == "f" else v[:1] if v[0] == "d" else v
            for k, v in listing.items()}


def find_stored(r, batch):
    """Return (kind, path): where the copy of an item is now, also if the disk has another name."""
    n, told = "%03d" % r["n"], r["stored"]
    kind = r.get("kind") or ("quarantined" if os.path.basename(os.path.dirname(told)) == n else "relocated")
    places = [os.path.join(batch, n, os.path.basename(told))] if kind == "quarantined" else []
    places.append(told)
    if OS.name == "Windows":
        places.append(batch[:2] + told[2:])
    return kind, next((p for p in places if exists(p)), told)


def restore_one(r, batch, version, snap, apply):
    """Put one item back. Raises with the reason if that is not possible or not certain."""
    dst = r["original"]
    kind, src = find_stored(r, batch)
    if OS.parse(dst) != (dst, None) or OS.parse(src) != (src, None) or any(inside(dst, p) for p in OS.protect_tree):
        raise RuntimeError("not plain, allowed paths: %r, %r" % (src, dst))
    if not (r["state"] == "moved" or r["state"].startswith(("moved /", "copy verified"))):
        raise RuntimeError("this copy was never finished (state: %s), so it is not a backup" % r["state"])
    if not exists(src):
        raise RuntimeError("the stored copy is missing: " + src)
    sums = os.path.join(batch, "%03d" % r["n"], "sha256.json")
    if not exists(sums):
        raise RuntimeError("its checksums are missing, so it cannot be verified: " + sums)

    def shortcut():  # what relocate --link left behind
        return is_link(dst) and OS.same(OS.link_target(dst), r["stored"])
    if exists(dst) and not shortcut():
        raise RuntimeError("it exists; it will not be overwritten")
    up = os.path.dirname(dst)
    while not is_folder(up):
        if os.path.dirname(up) == up:
            raise RuntimeError("its disk is not connected")
        up = os.path.dirname(up)
    need = max(r["bytes"], r.get("size", 0))
    if shutil.disk_usage(OS.x(up)).free < need * 1.05 + 1024**3:
        raise RuntimeError("it needs %s, not enough free space" % gib(need))
    stop = OS.obstacles(src, snap)
    if stop:
        raise RuntimeError("the stored copy is " + stop[0])
    if not apply:
        print("would restore %s  %s" % (gib(r["bytes"]), dst))
        return
    tmp, before, now = copy_aside(src, os.path.join(os.path.dirname(dst), ".safeclean-new"), private=False)
    now = json.loads(json.dumps(now))
    if (now if version >= 2 else without_attributes(now)) != load_json(sums):
        if kind == "quarantined":
            raise RuntimeError("the stored copy is no longer what was moved, so it may be damaged; "
                               "it was not put in place: " + tmp)
        print("    note: changed since it was relocated; you get the changed version")
    stop = OS.obstacles(src, OS.snapshot())
    if stop or fingerprint(src) != before:
        raise RuntimeError("the stored copy is being used or changed; nothing was put in place: " + tmp)
    if not exists(dst):
        OS.rename_new(tmp, dst)
    else:
        aside = temp_name(dst, "link")
        OS.rename_new(dst, aside)
        try:
            if not (is_link(aside) and OS.same(OS.link_target(aside), r["stored"])):
                raise RuntimeError("something new is in its place now; it stays")
            OS.rename_new(tmp, dst)
        except Exception:
            OS.rename_new(aside, dst)
            raise
        OS.unlink(aside, "l", 0)
    print("restored %s" % dst)


def cmd_restore(a):
    mf = os.path.abspath(a.manifest)
    man = load_json(mf)
    if man.get("system", OS.name) != OS.name:
        die("this manifest was written on " + man["system"])
    todo = [r for r in man["items"] if a.item in (None, r["n"])]
    if not todo:
        die("no such item in the manifest")
    failed, snap = 0, OS.snapshot()
    for r in todo:
        try:
            restore_one(r, os.path.dirname(mf), man.get("version", 1), snap, a.apply)
        except Exception as e:
            failed += 1
            print("SKIP    %s  (%s)" % (r.get("original"), e))
    print("The stored copies were kept." if a.apply else "DRY RUN: nothing was changed. Add --apply to do it.")
    sys.exit(1 if failed else 0)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("size", "check", "quarantine", "relocate", "restore"):
        s = sub.add_parser(name)
        if name in ("size", "check", "quarantine"):
            s.add_argument("paths", nargs="+")
        if name == "quarantine":
            s.add_argument("--dest", required=True, help="folder on another volume")
        if name == "relocate":
            s.add_argument("path")
            s.add_argument("--to", required=True, help="the exact new path, on another volume")
            s.add_argument("--manifest-dir", dest="dest", required=True, help="folder for the manifest, same volume as --to")
            s.add_argument("--link", action="store_true", help="leave a link at the old path (on Windows a junction)")
        if name in ("check", "quarantine", "relocate"):
            s.add_argument("--ack", action="append", default=[], metavar="CODE[=PATH]",
                           help="only after the user agreed to exactly this point for exactly this path; CODE is "
                                "one of %s" % ", ".join(ACKS))
        if name == "restore":
            s.add_argument("manifest")
            s.add_argument("--item", type=int)
        if name in ("quarantine", "relocate", "restore"):
            s.add_argument("--apply", action="store_true", help="really do it")
        if name in ("quarantine", "relocate"):
            s.add_argument("--reason", default="", help="kept in the manifest")
    a = ap.parse_args()
    why = OS.unfit()
    if why:
        die(why)
    if a.cmd == "size":
        for p in a.paths:
            p, why = OS.parse(os.path.abspath(p))
            if why:
                die(why)
            skipped = []
            i = measure(p, skipped)
            print("%12s on disk  %12s its own  %8d files  %s  %s%s" % (
                gib(i["alloc"]), gib(i["own"]), i["files"],
                time.strftime("%Y-%m-%d %H:%M", time.localtime(i["newest"])), p,
                "  (%d folders could not be read)" % len(skipped) if skipped else ""))
    elif a.cmd == "check":
        sys.exit(1 if judge(a.paths, a.ack)[1] else 0)
    elif a.cmd == "quarantine":
        cmd_move(a)
    elif a.cmd == "relocate":
        a.paths = [a.path]
        cmd_move(a, exact=a.to)
    else:
        cmd_restore(a)


if __name__ == "__main__":
    main()
