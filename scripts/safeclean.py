#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""safeclean - free disk space on macOS by moving, never by plainly deleting.

  safeclean.py size  PATH...                       real size (APFS clones are not counted twice)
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
import argparse, ctypes, datetime, fcntl, hashlib, json, os, re, shutil, stat, struct, subprocess
import sys, time, unicodedata

if sys.platform != "darwin":
    sys.exit("safeclean only supports macOS")

HOME = os.path.realpath(os.path.expanduser("~"))


def H(*p):
    return os.path.join(HOME, *p)


# Nothing at, inside, or above these may ever be touched.
PROTECT_TREE = [
    "/System", "/Library", "/usr", "/bin", "/sbin", "/dev", "/cores", "/private/etc",
    "/private/var/db", "/private/var/root", "/private/var/vm", "/private/var/protected",
    "/private/var/run", "/private/var/log",
    H(".ssh"), H(".gnupg"), H(".aws"), H(".azure"), H(".kube"), H(".config"), H(".password-store"),
    H(".claude"), H(".agents"), H(".codex", "sessions"), H(".codex", "archived_sessions"),
    H("Library", "Keychains"), H("Library", "Mail"), H("Library", "Messages"),
    H("Library", "Safari"), H("Library", "Photos"), H("Library", "Calendars"),
    H("Library", "Mobile Documents"), H("Library", "CloudStorage"), H("Library", "Containers"),
    H("Library", "Group Containers"), H("Library", "Preferences"), H("Library", "Accounts"),
    H("Library", "Cookies"), H("Library", "Biome"),
    H("Library", "Application Support", "MobileSync"),
    H("Library", "Application Support", "AddressBook"),
]
# These and everything above them are refused, but items inside are judged on their own.
PROTECT_SELF = [
    "/Applications", "/Users", "/Users/Shared", "/Volumes", "/opt", "/private/tmp",
    "/private/var/tmp", "/private/var/folders", HOME,
    H("Library"), H("Library", "Application Support"), H("Library", "Caches"),
    H("Library", "Developer"), H(".cache"), H(".cargo"), H(".rustup"), H(".local"), H(".codex"),
    H("Desktop"), H("Documents"), H("Downloads"), H("Movies"), H("Music"), H("Pictures"),
    H("Applications"),
]
# Only here may something be moved without the user having agreed to that very path.
CACHE_ZONES = [H("Library", "Caches"), H(".cache"), H("Library", "Developer", "Xcode", "DerivedData"),
               "/private/tmp", "/private/var/tmp"]
# Libraries and backups that look like one item but hold irreplaceable data.
PRECIOUS = (".photoslibrary", ".musiclibrary", ".tvlibrary", ".imovielibrary", ".fcpbundle",
            ".sparsebundle", ".backupbundle", "backups.backupdb")
SENSITIVE = re.compile(
    r"^(\.env(\.(?!example|sample|template).*)?|id_(rsa|dsa|ecdsa|ed25519).*|wallet\.dat|"
    r"licen[cs]e[^/]*\.dat|licen[cs]e[_-]?backup.*|credentials?(\.json|\.toml)?|\.netrc|"
    r".*\.(p12|pfx|jks|keystore|kdbx|mobileprovision|p8))$", re.I)
ACKS = ("location", "git", "sensitive", "recent")
RECENT_HOURS = 24
KEEP_FREE = 20 * 1024**3  # leave at least this much on the destination
SF_DATALESS = 0x40000000  # the content is in the cloud, not on this disk
LOCKED = 0x2 | 0x20000 | 0x80000  # UF_IMMUTABLE, SF_IMMUTABLE, SF_RESTRICTED


def die(msg, code=2):
    print("REFUSED: " + msg, file=sys.stderr)
    sys.exit(code)


def gib(n):
    return "%.2f GiB" % (n / 1024**3)


def nfc(s):
    return unicodedata.normalize("NFC", s)


def inside(path, root):
    a, b = nfc(path).casefold(), nfc(root).casefold()  # the default APFS ignores case
    return a == b or a.startswith(b.rstrip("/") + "/")


def walk(root, skipped=None):
    """Yield (path, lstat) for root and everything below. Never follows links.

    Errors raise, unless a list is given to collect what could not be read.
    """
    try:
        st = os.lstat(root)
        names = []
        if stat.S_ISDIR(st.st_mode):
            with os.scandir(root) as it:
                names = sorted(e.name for e in it)
    except OSError:
        if skipped is None:
            raise
        skipped.append(root)
        return
    yield root, st
    for n in names:
        yield from walk(os.path.join(root, n), skipped)


# ---------- system calls Python does not wrap ----------
_libc = ctypes.CDLL(None, use_errno=True)


def private_size(path, fallback):
    """Bytes that belong to this file alone, i.e. are not shared with an APFS clone."""
    al = struct.pack("=HHIIIII", 5, 0, 0x80000000, 0, 0, 0, 0x8)  # ATTR_CMNEXT_PRIVATESIZE
    buf = ctypes.create_string_buffer(64)
    if _libc.getattrlist(os.fsencode(path), al, buf, ctypes.c_size_t(64), ctypes.c_uint(0x21)) != 0:
        return fallback
    returned = struct.unpack_from("=I", buf.raw, 20)[0]
    return struct.unpack_from("=q", buf.raw, 24)[0] if returned & 0x8 else fallback


def rename_new(src, dst):
    """Rename that fails if dst exists, instead of silently replacing it."""
    if _libc.renamex_np(os.fsencode(src), os.fsencode(dst), ctypes.c_uint(0x4)) != 0:  # RENAME_EXCL
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e), src, None, dst)


def flush_volume(path):
    """Have the drive itself write everything, so that pulling the plug now loses nothing."""
    if _libc.sync_volume_np(os.fsencode(path), ctypes.c_int(0x1 | 0x2)) != 0:  # FULLSYNC | WAIT
        raise RuntimeError("could not flush the copy to the device: " + os.strerror(ctypes.get_errno()))


# ---------- checks ----------
def measure(root, skipped=None):
    alloc = priv = logical = files = 0
    newest, newest_path, seen = 0, "", set()
    for p, st in walk(root, skipped):
        if st.st_mtime > newest:
            newest, newest_path = st.st_mtime, p
        if stat.S_ISREG(st.st_mode):
            files += 1
            logical += st.st_size
            if (st.st_dev, st.st_ino) in seen:
                continue
            seen.add((st.st_dev, st.st_ino))
            a = st.st_blocks * 512
            alloc += a
            priv += private_size(p, a)
    return dict(alloc=alloc, private=priv, logical=logical, files=files, newest=newest,
                newest_path=newest_path)


def open_files():
    """Every open file, running program and working folder this user can see."""
    try:
        out = subprocess.run(["/usr/sbin/lsof", "-nPw", "-Fpcn"], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=dict(os.environ, LC_ALL="en_US.UTF-8"),
                             timeout=180).stdout
    except Exception as e:
        die("could not list open files (%s); not guessing" % e)
    rows, pid, cmd = [], "", ""
    for line in out.decode("utf-8", "replace").splitlines():
        if line[:1] == "p":
            pid = line[1:]
        elif line[:1] == "c":
            cmd = line[1:]
        elif line[:2] == "n/":
            raw = line[1:]
            if "\\x" in raw:  # lsof escapes bytes it cannot print
                raw = re.sub(rb"\\x([0-9a-fA-F]{2})", lambda m: bytes([int(m.group(1), 16)]),
                             raw.encode()).decode("utf-8", "replace")
            rows.append((raw, cmd, pid))
    if len(rows) < 20:
        die("the list of open files looks incomplete; not guessing")
    return rows


def literal(path):
    """Why this is not one plain, absolute path, or None."""
    if not path or path != path.strip() or any(ord(c) < 32 for c in path):
        return "empty path, or stray space / control character: %r" % path
    if not path.startswith("/"):
        return "not an absolute path: %r" % path
    if any(c in path for c in "*?$~`") or ".." in path.split("/") or "//" in path:
        return "contains a wildcard, ~, $, .. or //; give the one literal path: %r" % path
    return None


def check(path, opened):
    """Return (hard, ask, info). hard = never allowed. ask = needs the user's explicit yes."""
    hard, ask = [], []
    why = literal(path)
    if why:
        return [why], ask, {}
    path = path.rstrip("/") or "/"
    if not os.path.lexists(path):
        return ["does not exist: %r" % path], ask, {}
    if os.path.islink(path):
        return ["is a symbolic link -> %s" % os.readlink(path)], ask, {}
    real = os.path.realpath(path)
    if nfc(real) != nfc(path):
        return ["reached through a link; the real path is %r" % real], ask, {}
    if os.path.ismount(path):
        return ["is a mount point (a whole volume)"], ask, {}
    for p in PROTECT_TREE:
        if inside(path, p) or inside(p, path):
            hard.append("protected location: " + p)
    for p in PROTECT_SELF:
        if inside(p, path):
            hard.append("is, or contains, the protected folder " + p)
    if len([c for c in path.split("/") if c]) < 3:
        hard.append("too close to the root of the disk")
    if hard:
        return hard, ask, {}

    if not any(inside(path, z) for z in CACHE_ZONES):
        ask.append(("location", "not a known cache or temporary folder, so it may be the only copy"))

    dev, uid = os.lstat(path).st_dev, os.getuid()
    git, sens = [], []
    try:
        for p, st in walk(path):
            m, name = st.st_mode, os.path.basename(p)
            if st.st_dev != dev:
                hard.append("another volume is mounted inside: " + p)
            elif st.st_uid != uid:
                hard.append("holds items of another user or the system: " + p)
            elif not (stat.S_ISREG(m) or stat.S_ISDIR(m) or stat.S_ISLNK(m)):
                hard.append("holds a socket, pipe or device: " + p)
            elif st.st_flags & SF_DATALESS:
                hard.append("its content is in the cloud, not on this disk: " + p)
            elif st.st_flags & LOCKED or (stat.S_ISDIR(m) and m & 0o700 != 0o700):
                hard.append("locked or read-only, so it could not be removed completely: " + p)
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
        ask.append(("git", "%d git repositories (work may be unpushed): %s" % (len(git), git[:5])))
    if sens:
        ask.append(("sensitive", "%d licence / key / credential files: %s" % (len(sens), sens[:5])))
    if hard:
        return hard, ask, {}

    info = measure(path)
    age = (time.time() - info["newest"]) / 3600
    if age < RECENT_HOURS:
        ask.append(("recent", "changed %.1f h ago: %s" % (age, info["newest_path"])))
    users = sorted({"%s(pid %s)" % (c, p) for f, c, p in opened if inside(f, path)})
    if users:
        hard.append("in use right now by: " + ", ".join(users[:8]))
    return hard, ask, info


def judge(paths, acks):
    """Print a verdict for every path. Returns the items and whether anything stands in the way."""
    for p in paths:
        if p != "/" and p.rstrip("/") == "":
            die("empty path: %r" % p)
    norm = [p.rstrip("/") for p in paths]
    for i, p in enumerate(norm):
        for q in norm[i + 1:]:
            if inside(p, q) or inside(q, p):
                die("these overlap: %r and %r" % (p, q))
    opened, items, bad = open_files(), [], False
    for p in paths:
        hard, ask, info = check(p, opened)
        todo = [a for a in ask if a[0] not in acks]
        print("[%s] %s" % ("BLOCKED" if hard else "ASK USER" if todo else "OK", p))
        if info:
            print("    %s on disk, %s really its own, %d files, last change %s" % (
                gib(info["alloc"]), gib(info["private"]), info["files"],
                time.strftime("%Y-%m-%d %H:%M", time.localtime(info["newest"]))))
            if info["private"] < info["alloc"] * 0.5:
                print("    note: mostly shared APFS clones, removing it frees little")
        for h in hard:
            print("    never: " + h)
        for code, why in ask:
            print("    %s: %s%s" % (code, why, "  (acknowledged)" if code in acks else ""))
        bad = bad or bool(hard or todo)
        items.append((p.rstrip("/"), info))
    return items, bad


# ---------- copy, compare, remove ----------
def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        fcntl.fcntl(f, 48, 1)  # F_NOCACHE: prefer what is on the disk over what is in memory
        for b in iter(lambda: f.read(4 << 20), b""):
            h.update(b)
    return h.hexdigest()


def fingerprint(root):
    """Cheap identity of a tree: changes if anything is written, added, replaced or removed."""
    return [(os.path.relpath(p, root), st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino)
            for p, st in walk(root)]


def contents(root):
    out = {}
    for p, st in walk(root):
        rel = nfc(os.path.relpath(p, root))
        if rel in out:
            raise RuntimeError("two names that differ only in their encoding: " + rel)
        if stat.S_ISREG(st.st_mode):
            out[rel] = ["f", st.st_size, sha(p)]
        elif stat.S_ISLNK(st.st_mode):
            out[rel] = ["l", os.readlink(p)]
        else:
            out[rel] = ["d"]
    return out


def copy_verified(src, dst):
    """Copy, flush, compare byte for byte. Returns (fingerprint of src, contents). Raises on doubt."""
    if os.path.lexists(dst):
        raise RuntimeError("target already exists: " + dst)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    before = fingerprint(src)
    subprocess.run(["/usr/bin/ditto", src, dst], check=True)
    flush_volume(os.path.dirname(dst))
    a, b = contents(src), contents(dst)
    if a != b:
        diff = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
        raise RuntimeError("copy differs from the original in %d items, e.g. %s" % (len(diff), diff[:3]))
    if fingerprint(src) != before:
        raise RuntimeError("the original changed while it was being copied")
    return before, a


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.flush()
        fcntl.fcntl(f, fcntl.F_FULLFSYNC)
    os.replace(tmp, path)


def remove_original(path, before):
    """Only ever called for a path whose verified copy exists.

    The original is first renamed, so that no program can still reach it by name, and looked at
    once more. If anything changed meanwhile it gets its name back and stays.
    """
    if not shutil.rmtree.avoids_symlink_attacks:
        raise RuntimeError("this Python cannot remove folders safely")
    if fingerprint(path) != before:
        raise RuntimeError("the original changed after it was copied")
    if any(inside(f, path) for f, _, _ in open_files()):
        raise RuntimeError("a program opened it meanwhile")
    aside = os.path.join(os.path.dirname(path), ".safeclean-removing-%d-%d" % (os.getpid(), time.time_ns()))
    rename_new(path, aside)
    problem = None
    try:
        if fingerprint(aside) != before:
            problem = "the original changed at the last moment"
        elif any(inside(f, aside) for f, _, _ in open_files()):
            problem = "a program opened it at the last moment"
    except BaseException as e:
        problem = "the last check failed: %s" % e
    if problem:
        try:
            rename_new(aside, path)
        except OSError as e:
            problem += "; it is complete but now named %s (%s)" % (aside, e)
        raise RuntimeError(problem)
    try:
        if os.path.isdir(aside):
            shutil.rmtree(aside)
        else:
            os.unlink(aside)
    except OSError as e:
        raise RuntimeError("the copy is complete and verified, but part of the original could not "
                           "be removed: %s (leftover: %s)" % (e, aside))


def cmd_move(a, exact=None):
    why = literal(a.dest) or (exact and literal(exact))
    if why:
        die(why)
    dest = a.dest.rstrip("/")
    up = os.path.dirname(dest)
    if not os.path.isdir(up) or nfc(os.path.realpath(dest)) != nfc(dest):
        die("the destination's parent folder must exist and must not be reached through a link")
    items, bad = judge(a.paths, a.ack)
    if bad:
        die("nothing was changed. Settle every BLOCKED / ASK USER line first")
    ddev = os.stat(up).st_dev
    for p, _ in items:
        if os.lstat(p).st_dev == ddev:
            die("same volume as %r: moving it there would free nothing" % p)
        if inside(dest, p):
            die("the destination lies inside %r" % p)
    need = sum(max(i["alloc"], i["logical"]) for _, i in items)
    free = shutil.disk_usage(up).free
    if free < need * 1.05 + KEEP_FREE:
        die("not enough room at the destination: need %s, free %s" % (gib(need), gib(free)))
    if exact:
        exact = exact.rstrip("/")
        eup = os.path.dirname(exact)
        if not os.path.isdir(eup) or nfc(os.path.realpath(eup)) != nfc(eup):
            die("--to must lie in an existing folder that is not reached through a link")
        if os.path.lexists(exact):
            die("%r already exists; it will not be overwritten" % exact)
        if os.stat(eup).st_dev != ddev or inside(exact, dest):
            die("--to must be on the same volume as --manifest-dir, outside it")
    print("total %s -> %s" % (gib(need), exact or dest))
    if not a.apply:
        print("DRY RUN: nothing was changed. Add --apply to do it.")
        return
    batch = os.path.join(dest, datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
    os.makedirs(batch)
    mf = os.path.join(batch, "manifest.json")
    man = dict(tool="safeclean", created=time.strftime("%Y-%m-%d %H:%M:%S"), reason=a.reason, items=[])
    save_json(mf, man)
    failed = 0
    for n, (p, info) in enumerate(items, 1):
        sub = os.path.join(batch, "%03d" % n)
        os.makedirs(sub)
        stored = exact or os.path.join(sub, os.path.basename(p))
        rec = dict(n=n, original=p, stored=stored, bytes=info["alloc"], files=info["files"], state="copying")
        man["items"].append(rec)
        save_json(mf, man)
        try:
            before, listing = copy_verified(p, stored)
            save_json(os.path.join(sub, "sha256.json"), listing)
            rec["state"] = "copy verified, removing the original"
            save_json(mf, man)
            remove_original(p, before)
            rec["state"] = "moved"
            print("moved   %s  %s" % (gib(info["alloc"]), p))
            if getattr(a, "link", False):
                os.symlink(stored, p)
                rec["link"] = True
                print("linked  %s -> %s" % (p, stored))
        except Exception as e:
            failed += 1
            rec["state"] += " / stopped: %s" % e
            print("STOPPED %s  (%s)" % (p, e), file=sys.stderr)
        save_json(mf, man)
    print("manifest: " + mf)
    sys.exit(1 if failed else 0)


def cmd_restore(a):
    with open(a.manifest, encoding="utf-8") as f:
        man = json.load(f)
    todo = [r for r in man["items"] if a.item in (None, r["n"])]
    if not todo:
        die("no such item in the manifest")
    failed = 0
    for r in todo:
        src, dst = r["stored"], r["original"]
        ours = os.path.islink(dst) and os.readlink(dst) == src  # the shortcut relocate --link left
        up = os.path.dirname(dst)
        while not os.path.isdir(up):
            up = os.path.dirname(up)
        if literal(dst) or literal(src):
            print("SKIP    not plain paths: %r, %r" % (src, dst)); failed += 1
        elif not os.path.lexists(src):
            print("MISSING %s" % src); failed += 1
        elif os.path.lexists(dst) and not ours:
            print("SKIP    %s exists; it will not be overwritten" % dst); failed += 1
        elif shutil.disk_usage(up).free < r["bytes"] * 1.05:
            print("SKIP    %s needs %s, not enough free space" % (dst, gib(r["bytes"]))); failed += 1
        elif not a.apply:
            print("would restore %s  %s" % (gib(r["bytes"]), dst))
        else:
            tmp = os.path.join(os.path.dirname(dst), ".safeclean-restoring-%d-%d" % (os.getpid(), time.time_ns()))
            try:
                _, now = copy_verified(src, tmp)
                if ours:
                    os.unlink(dst)
                rename_new(tmp, dst)
                print("restored %s" % dst)
                lst = os.path.join(os.path.dirname(os.path.abspath(a.manifest)), "%03d" % r["n"], "sha256.json")
                if os.path.exists(lst):
                    with open(lst, encoding="utf-8") as f:
                        if json.load(f) != now:
                            print("    note: it was changed after it had been moved; you now have the changed version")
            except Exception as e:
                failed += 1
                print("STOPPED %s  (%s; a partial copy may be at %s)" % (dst, e, tmp), file=sys.stderr)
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
            s.add_argument("--link", action="store_true", help="leave a symbolic link at the old path")
        if name in ("check", "quarantine", "relocate"):
            s.add_argument("--ack", action="append", default=[], choices=ACKS,
                           help="only after the user agreed to exactly this point for exactly this path")
        if name == "restore":
            s.add_argument("manifest")
            s.add_argument("--item", type=int)
        if name in ("quarantine", "relocate", "restore"):
            s.add_argument("--apply", action="store_true", help="really do it")
        if name in ("quarantine", "relocate"):
            s.add_argument("--reason", default="", help="kept in the manifest")
    a = ap.parse_args()
    if os.geteuid() == 0:
        die("never run this with sudo")
    if a.cmd == "size":
        for p in a.paths:
            skipped = []
            i = measure(p, skipped)
            print("%12s on disk  %12s its own  %8d files  %s  %s%s" % (
                gib(i["alloc"]), gib(i["private"]), i["files"],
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
