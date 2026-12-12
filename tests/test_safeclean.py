#!/usr/bin/env python3
"""Self-contained tests for both systems: python3 -I tests/test_safeclean.py

Works on made-up files in a new temporary folder. Real folders of yours are only ever passed to
`check`, which changes nothing. The "other volume" is
  macOS:   a small disk image that the test creates and ejects
  Windows: the drive named by SAFECLEAN_TEST_VOLUME, for example T:\\ (25 GB free or more). Use a
           spare or virtual disk. The test makes one folder there and removes it again.
"""
import contextlib, glob, importlib.util, io, mmap, os, shutil, stat, subprocess, sys, tempfile, time, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(ROOT, "scripts", "safeclean.py")
OLD = time.time() - 5 * 86400
MAC, WIN = sys.platform == "darwin", sys.platform == "win32"
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("safeclean", TOOL)
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)
HOME, J, X = sc.OS.home, os.path.join, sc.OS.x


def run(*args, env=None):
    r = subprocess.run([sys.executable, "-I", TOOL, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       env=dict(os.environ, **env) if env else None)
    return r.returncode, r.stdout.decode("utf-8", "replace")


def age(root):
    for p, e in reversed(list(sc.walk(root))):
        if e.kind != "l" or os.utime in os.supports_follow_symlinks:
            os.utime(X(p), (OLD, OLD), **({"follow_symlinks": False} if e.kind == "l" else {}))


def read(path):
    with open(X(path), "rb") as f:
        return f.read()


def write(path, data, mode="wb"):
    with open(X(path), mode) as f:
        f.write(data)


def wipe(root):
    """Remove a folder this test made."""
    assert "safeclean-test-" in os.path.basename(root)

    def again(call, path, _):
        os.chmod(path, stat.S_IWRITE)
        call(path)
    shutil.rmtree(X(root), onerror=again)


def patch(case, obj, name, value):
    old = getattr(obj, name)
    case.addCleanup(setattr, obj, name, old)
    setattr(obj, name, value)
    return old


class WindowsPaths(unittest.TestCase):
    """Pure text rules, so they can be checked on any system."""

    def test_refused(self):
        for p in ["", " ", "C:", "C:x", "x\\y", ".", "..\\x", "~", "~\\Desktop", "%USERPROFILE%\\x", "$env:TEMP\\x",
                  "C:\\a\\$env:TEMP", "C:\\%TEMP%", "C:\\a\\*", "C:\\a\\b?", "C:\\a\\..\\Windows", "C:\\a\\.\\b", "C:\\a\\\\b",
                  "C:\\a/../b", "\\\\server\\share\\x", "//server/share/x", "\\\\?\\C:\\x", "\\\\.\\C:", "C:\\a:stream",
                  "C:\\a\\b.", "C:\\a \\b", "C:\\a\\b ", " C:\\a", "C:\\a\\nul", "C:\\CON\\x", "C:\\a\\com1.txt", "C:\\a\nb",
                  "/c/Users/me", "\\Users\\me", "C:\\a\"b", "C:\\a|b", "C:\\a`b", "-rf", "/S"]:
            with self.subTest(path=p):
                self.assertIsNotNone(sc.win_parse(p)[1])

    def test_accepted(self):
        for p, want in [("C:\\a\\b", "C:\\a\\b"), ("c:/a/b/", "C:\\a\\b"), ("D:\\", "D:\\"), ("C:\\a\\b\\", "C:\\a\\b"),
                        ("C:\\项目\\构建 输出", "C:\\项目\\构建 输出"), ("C:\\a\\-rf", "C:\\a\\-rf"), ("C:\\a\\.git", "C:\\a\\.git"),
                        ("C:\\a\\console", "C:\\a\\console"), ("C:\\a\\~x", "C:\\a\\~x"), ("C:\\a\\it's [1] (2) & 3", "C:\\a\\it's [1] (2) & 3")]:
            with self.subTest(path=p):
                self.assertEqual(sc.win_parse(p), (want, None))


@unittest.skipIf(WIN and not os.environ.get("SAFECLEAN_TEST_VOLUME"), "set SAFECLEAN_TEST_VOLUME to a spare drive")
class Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = sc.OS.real(tempfile.mkdtemp(prefix="safeclean-test-", dir="/private/tmp" if MAC else None))
        if MAC:
            cls.vol = J(cls.tmp, "volume")
            os.mkdir(cls.vol)
            img = J(cls.tmp, "disk.sparseimage")
            subprocess.run(["hdiutil", "create", "-quiet", "-type", "SPARSE", "-size", "40g", "-fs", "APFS",
                            "-volname", "safeclean-test", img], check=True)
            subprocess.run(["hdiutil", "attach", "-quiet", "-nobrowse", "-mountpoint", cls.vol, img], check=True)
        else:
            cls.vol = tempfile.mkdtemp(prefix="safeclean-test-", dir=os.environ["SAFECLEAN_TEST_VOLUME"])

    @classmethod
    def tearDownClass(cls):
        assert "safeclean-test-" in os.path.basename(cls.tmp)
        if MAC:
            subprocess.run(["hdiutil", "detach", "-quiet", "-force", cls.vol], check=True)
            assert not os.path.ismount(cls.vol)
            wipe(cls.tmp)
        else:
            wipe(cls.vol)
            wipe(cls.tmp)

    def setUp(self):
        self.src = J(self.tmp, "src-" + self.id().split(".")[-1])
        self.q = J(self.vol, "q-" + self.id().split(".")[-1])

    def make(self, name="some folder 空格", files=None):
        root = J(self.src, name)
        for k, v in (files or {"a.bin": b"x" * 3000000, "sub 子/b.txt": b"hello", "-rf": b"dash", "empty": b""}).items():
            p = J(root, *k.split("/"))
            os.makedirs(X(os.path.dirname(p)), exist_ok=True)
            write(p, v)
        age(root)
        return root

    def ok(self, *args):
        code, out = run(*args)
        self.assertEqual(code, 0, out)
        return out

    def refused(self, needle, *args):
        code, out = run(*args)
        self.assertNotEqual(code, 0, out)
        self.assertIn(needle, out)
        return out

    def manifest(self):
        return glob.glob(J(glob.escape(self.q), "*", "manifest.json"))

    # ----- what must never pass -----
    def test_dangerous_paths_are_blocked(self):
        common = [HOME, HOME + os.sep, J(HOME, "Desktop"), J(HOME, "Documents"), J(HOME, ".ssh"), J(HOME, ".ssh", "id_rsa"),
                  J(HOME, "*"), "~", J("~", "Desktop"), "$HOME", ".", "-rf", "*", HOME + os.sep * 2 + "Desktop", "x\ny"]
        mac = ["/", "/Users", HOME + "/Library", HOME + "/Library/Application Support", HOME + "/Library/Caches", "/Applications",
               "/Volumes", "/private/tmp", "/private/var/folders", "/System/Library", "/Library/Developer", "/usr/local", "/tmp",
               "/etc", HOME + "/Library/Keychains", HOME.upper() + "/DESKTOP", HOME + "/../" + os.path.basename(HOME), HOME + "/Desktop "]
        win = ["C:\\", "C:/", "C:\\Windows", "c:\\windows\\system32", "C:\\Windows\\Installer", "C:\\Program Files", "C:\\PROGRA~1",
               "C:\\ProgramData", "C:\\Users", "C:\\Users\\Default", "C:\\Users\\Public", HOME.upper() + "\\DESKTOP", HOME.replace("\\", "/"),
               HOME + "\\AppData", HOME + "\\AppData\\Local", HOME + "\\AppData\\Roaming", HOME + "\\AppData\\Local\\Temp",
               HOME + "\\AppData\\Local\\Packages", HOME + "\\AppData\\Roaming\\Microsoft", HOME + "\\AppData\\Local\\Microsoft\\Windows",
               "C:\\System Volume Information", "C:\\$Recycle.Bin", "%TEMP%", "\\\\localhost\\c$\\Users"]
        for p in common + (mac + [self.vol] if MAC else win + [os.environ["SAFECLEAN_TEST_VOLUME"]]):
            with self.subTest(path=p):
                self.refused("BLOCKED", "check", "--", p)
        self.refused("empty path", "check", "--", "")

    def test_in_use_is_blocked(self):
        d = self.make()
        with open(J(d, "a.bin")):
            self.refused("in use", "check", d)
        self.ok("check", d)
        p = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"], cwd=d)
        try:
            time.sleep(1)
            self.refused("in use", "check", d)
        finally:
            p.kill()
            p.wait()

    def test_media_library_is_blocked(self):
        self.refused("media library", "check", self.make("lib", {"My.photoslibrary/x": b"1"}))

    # ----- what needs the user -----
    def test_judgement_calls_ask(self):
        self.refused("git repositories", "check", self.make("repo", {".git/HEAD": b"1"}))
        self.refused("sensitive", "check", self.make("keys", {".env": b"1"}))
        self.ok("check", "--ack", "sensitive", self.make("keys2", {".env": b"1"}))
        d = self.make("fresh")
        os.utime(J(d, "a.bin"))
        self.refused("recent", "check", d)
        d = self.make("only copy")
        self.ok("check", d)  # a temporary folder needs no question ...
        patch(self, sc.OS, "cache_zones", [])  # ... the same folder anywhere else does
        _, hard, ask, _ = sc.check(d, [])
        self.assertEqual((hard, [c for c, _ in ask]), ([], ["location"]))

    # ----- moving -----
    def test_dry_run_is_the_default(self):
        d = self.make()
        self.assertIn("DRY RUN", self.ok("quarantine", "--dest", self.q, d))
        self.assertTrue(os.path.exists(J(d, "a.bin")))
        self.assertFalse(os.path.exists(self.q))

    def test_quarantine_and_restore(self):
        d = self.make()
        before = sc.contents(d)
        self.ok("quarantine", "--dest", self.q, "--apply", d)
        self.assertFalse(os.path.lexists(d))
        self.assertEqual(os.listdir(self.src), [])
        mf, = self.manifest()
        self.assertEqual(sc.load_json(mf)["items"][0]["state"], "moved")
        self.assertIn("would restore", self.ok("restore", mf))
        self.assertFalse(os.path.lexists(d))
        self.ok("restore", mf, "--apply")
        self.assertEqual(sc.contents(d), before)
        self.assertLess(abs(os.path.getmtime(J(d, "sub 子", "b.txt")) - OLD), 3)
        self.assertLess(abs(os.path.getmtime(J(d, "sub 子")) - OLD), 3)
        self.assertEqual(os.listdir(self.src), [os.path.basename(d)])
        self.refused("not be overwritten", "restore", mf, "--apply")

    def test_single_file(self):
        f = J(self.make("one"), "a.bin")
        self.ok("quarantine", "--dest", self.q, "--apply", f)
        self.assertFalse(os.path.exists(f))
        self.ok("restore", self.manifest()[0], "--apply")
        self.assertEqual(read(f), b"x" * 3000000)

    def test_one_bad_item_stops_everything(self):
        a, b = self.make("a"), self.make("b")
        os.utime(J(b, "a.bin"))
        self.refused("nothing was changed", "quarantine", "--dest", self.q, "--apply", a, b)
        self.refused("overlap", "quarantine", "--dest", self.q, "--apply", a, J(a, "sub 子"))
        self.refused("same volume", "quarantine", "--dest", J(self.src, "q"), "--apply", a)
        self.assertTrue(os.path.exists(J(a, "a.bin")) and os.path.exists(J(b, "a.bin")))
        self.assertFalse(os.path.exists(self.q))

    def test_relocate_with_link_and_back(self):
        d, new, taken = self.make(), J(self.vol, "new home 新"), J(self.vol, "taken")
        os.mkdir(taken)
        self.refused("not be overwritten", "relocate", d, "--to", taken, "--manifest-dir", self.q, "--apply")
        self.refused("literal path", "relocate", d, "--to", J(new, "..", "x"), "--manifest-dir", self.q, "--apply")
        self.refused("same volume as --manifest-dir", "relocate", d, "--to", J(self.src, "y"), "--manifest-dir", self.q, "--apply")
        self.assertTrue(os.path.exists(J(d, "a.bin")))
        self.ok("relocate", d, "--to", new, "--manifest-dir", self.q, "--link", "--apply")
        self.assertTrue(sc.is_link(d))
        self.assertTrue(sc.OS.same(sc.OS.link_target(d), new))
        self.assertTrue(os.path.exists(J(d, "a.bin")))
        self.refused("link", "check", d)
        self.refused("through a link", "check", J(d, "sub 子"))
        write(J(new, "a.bin"), b"edited", "ab")
        self.assertIn("changed since", self.ok("restore", self.manifest()[0], "--apply"))
        self.assertFalse(sc.is_link(d))
        self.assertEqual(os.path.getsize(J(d, "a.bin")), 3000006)
        self.assertEqual(os.path.getsize(J(new, "a.bin")), 3000006)

    def test_manifest_cannot_write_into_protected_places(self):
        d = self.make()
        self.ok("quarantine", "--dest", self.q, "--apply", d)
        mf, = self.manifest()
        man = sc.load_json(mf)
        man["items"][0]["original"] = J(HOME, ".ssh", "planted")
        sc.save_json(mf, man)
        self.refused("SKIP", "restore", mf, "--apply")
        self.assertFalse(os.path.lexists(J(HOME, ".ssh", "planted")))

    # ----- when something goes wrong half-way, the original must survive -----
    def after_copy(self, action):
        real = sc.OS.copy
        patch(self, sc.OS, "copy", lambda s, t, private=True: (real(s, t, private), action(s, t)))

    def scribble(self, path):
        write(path, b"Z", "r+b")

    def test_bad_copy_is_noticed(self):
        d = self.make()
        self.after_copy(lambda s, t: self.scribble(J(t, "a.bin")))
        with self.assertRaisesRegex(RuntimeError, "differs"):
            sc.copy_verified(d, J(self.q, "x"))
        self.assertTrue(os.path.exists(J(d, "a.bin")))

    def test_missing_and_extra_files_are_noticed(self):
        d = self.make()
        self.after_copy(lambda s, t: (os.unlink(J(t, "empty")), write(J(t, "more"), b"")))
        with self.assertRaisesRegex(RuntimeError, "differs from the original in 2 items"):
            sc.copy_verified(d, J(self.q, "x"))

    def test_write_during_copy_is_noticed(self):
        d = self.make()
        self.after_copy(lambda s, t: self.scribble(J(s, "-rf")))
        with self.assertRaises(RuntimeError):
            sc.copy_verified(d, J(self.q, "x"))

    def test_write_after_copy_is_noticed(self):
        d = self.make()
        fp = sc.fingerprint(d)
        self.scribble(J(d, "-rf"))
        with self.assertRaisesRegex(RuntimeError, "changed after"):
            sc.remove_original(d, fp)
        self.assertTrue(os.path.exists(J(d, "a.bin")))

    def test_write_at_the_last_moment_gives_the_name_back(self):
        d = self.make()
        fp, real = sc.fingerprint(d), sc.OS.rename_new

        def late(a, b):
            real(a, b)
            if "safeclean-removing" in b:
                self.scribble(J(b, "-rf"))
        patch(self, sc.OS, "rename_new", late)
        with self.assertRaisesRegex(RuntimeError, "last moment"):
            sc.remove_original(d, fp)
        self.assertEqual(os.listdir(self.src), [os.path.basename(d)])
        self.assertTrue(os.path.exists(J(d, "a.bin")))

    def test_open_at_the_last_moment_gives_the_name_back(self):
        d = self.make()
        fp, real, held = sc.fingerprint(d), sc.OS.rename_new, []
        self.addCleanup(lambda: [f.close() for f in held])

        def late(a, b):
            if "safeclean-removing" in a:
                held.pop().close()  # Windows cannot rename a folder while this is open
            real(a, b)
            if "safeclean-removing" in b:
                held.append(open(X(J(b, "a.bin")), "rb"))
        patch(self, sc.OS, "rename_new", late)
        with self.assertRaisesRegex(RuntimeError, "last moment"):
            sc.remove_original(d, fp)
        self.assertEqual(os.listdir(self.src), [os.path.basename(d)])

    def test_failed_flush_stops(self):
        d = self.make()
        patch(self, sc.OS, "flush", lambda p: (_ for _ in ()).throw(RuntimeError("could not flush")))
        with self.assertRaisesRegex(RuntimeError, "flush"):
            sc.copy_verified(d, J(self.q, "x"))
        self.assertTrue(os.path.exists(J(d, "a.bin")))

    def test_killed_at_any_moment_nothing_is_lost(self):
        """Whenever it dies, the original is complete or a complete, verified copy is."""
        files = {"f%02d/%03d" % (i % 7, i): os.urandom(2000 + i * 900) for i in range(220)}
        outcomes = set()
        d = self.make("victim", files)
        want = sc.contents(d)
        started = time.time()
        self.ok("quarantine", "--dest", self.q, "--apply", d)
        whole = time.time() - started
        self.ok("restore", self.manifest()[0], "--apply")
        for i in range(14):
            q = self.q + "-%d" % i
            p = subprocess.Popen([sys.executable, "-I", TOOL, "quarantine", "--dest", q, "--apply", d],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(whole * (0.25 + 0.06 * i))
            p.kill()
            p.wait()
            if sc.exists(d) and sc.contents(d) == want:
                outcomes.add("original")
                continue
            # gone, or half removed under its temporary name: then the copy must be complete
            self.assertFalse(sc.exists(d), "a damaged original kept its name")
            mf, = glob.glob(J(glob.escape(q), "*", "manifest.json"))
            stored = sc.load_json(mf)["items"][0]["stored"]
            self.assertEqual(sc.contents(stored), want)
            outcomes.add("copy")
            self.ok("restore", mf, "--apply")
            self.assertEqual(sc.contents(d), want)
        self.assertIn("original", outcomes)

    def test_rename_never_replaces(self):
        a, b = self.make("a"), self.make("b")
        with self.assertRaises(OSError):
            sc.OS.rename_new(J(a, "a.bin"), J(b, "a.bin"))
        self.assertTrue(os.path.exists(J(a, "a.bin")))

    def test_hard_links_are_not_counted_as_real_space(self):
        d = self.make("hard", {"in/big": os.urandom(8 << 20), "out/x": b""})
        os.link(J(d, "in", "big"), J(d, "out", "big"))
        i = sc.measure(J(d, "in"))
        self.assertGreaterEqual(i["alloc"], 8 << 20)
        self.assertEqual(i["own"], 0)
        i = sc.measure(d)
        self.assertLess(i["alloc"], 9 << 20)
        self.assertGreaterEqual(i["own"], 8 << 20)

    def test_a_taken_target_is_never_merged_into(self):
        """Another run, or any program, creates the target while this one is copying."""
        d, new = self.make(), J(self.vol, "contested")
        self.after_copy(lambda s, t: (os.mkdir(new), write(J(new, "a.bin"), b"someone else's")))
        with self.assertRaises(OSError):
            sc.copy_verified(d, new)
        self.assertEqual((os.listdir(new), read(J(new, "a.bin"))), (["a.bin"], b"someone else's"))
        self.assertTrue(os.path.exists(J(d, "a.bin")))

    def test_unfinished_or_damaged_copies_are_not_restored(self):
        d = self.make()
        self.ok("quarantine", "--dest", self.q, "--apply", d)
        mf, = self.manifest()
        man = sc.load_json(mf)
        stored = man["items"][0]["stored"]
        man["items"][0]["state"] = "copying / stopped: disk full"
        sc.save_json(mf, man)
        self.refused("never finished", "restore", mf, "--apply")
        man["items"][0]["state"] = "moved"
        sc.save_json(mf, man)
        sums = J(os.path.dirname(stored), "sha256.json")
        os.rename(sums, sums + ".away")
        self.refused("cannot be verified", "restore", mf, "--apply")
        os.rename(sums + ".away", sums)
        self.scribble(J(stored, "a.bin"))
        self.refused("may be damaged", "restore", mf, "--apply")
        self.assertFalse(sc.exists(d))

    def test_stored_copy_in_use_is_not_restored(self):
        d, new = self.make(), J(self.vol, "in use elsewhere")
        self.ok("relocate", d, "--to", new, "--manifest-dir", self.q, "--link", "--apply")
        with open(J(new, "a.bin"), "rb"):
            self.refused("in use", "restore", self.manifest()[0], "--apply")
        self.assertTrue(sc.is_link(d))

    def test_restore_spares_what_took_the_place_of_the_link(self):
        d, new = self.make(), J(self.vol, "behind a link")
        self.ok("relocate", d, "--to", new, "--manifest-dir", self.q, "--link", "--apply")

        def swap(s, t):
            sc.OS.unlink(d, "l", 0)
            os.mkdir(d)
            write(J(d, "new work"), b"irreplaceable")
        self.after_copy(swap)
        mf, = self.manifest()
        man = sc.load_json(mf)
        with self.assertRaisesRegex(RuntimeError, "something new"):
            sc.restore_one(man["items"][0], os.path.dirname(mf), 2, sc.OS.snapshot(), True)
        self.assertEqual(read(J(d, "new work")), b"irreplaceable")

    def test_a_file_that_arrives_during_the_removal_survives(self):
        d = self.make()
        fp, real, late = sc.fingerprint(d), sc.OS.unlink, []

        def unlink(p, kind, mode):
            if not late:
                late.append(J(os.path.dirname(p), "arrived late"))
                write(late[0], b"new")
            real(p, kind, mode)
        patch(self, sc.OS, "unlink", unlink)
        with self.assertRaisesRegex(RuntimeError, "leftover"):
            sc.remove_original(d, fp)
        self.assertEqual(read(late[0]), b"new")

    def test_parts_of_libraries_and_repositories(self):
        d = self.make("pics", {"My.photoslibrary/originals/1.heic": b"1", "repo/.git/objects/ab": b"1"})
        self.refused("BLOCKED", "check", J(d, "My.photoslibrary", "originals"))
        self.refused("git repository's history", "check", J(d, "repo", ".git", "objects"))

    def test_cloud_folders_by_name(self):
        for name in ("Dropbox", "Dropbox (Firma GmbH)", "OneDrive - Contoso", "Google Drive", "iCloudDrive", "我的坚果云", "Nextcloud"):
            self.assertEqual(sc.cloud_part(J(HOME, name, "x", "y")), name)
        for name in ("boxes", "dropbox-clone-project", "megaproject", "src"):
            self.assertIsNone(sc.cloud_part(J(HOME, name, "x")), name)

    def test_agreement_counts_for_one_path_only(self):
        a, b = self.make("a", {".env": b"1"}), self.make("b", {".env": b"1"})
        self.refused("which one", "check", "--ack", "sensitive", a, b)
        self.assertIn("[ASK USER] " + b, self.refused("[OK] " + a, "check", "--ack", "sensitive=" + a, a, b))
        self.ok("check", "--ack", "sensitive=" + a, "--ack", "sensitive=" + b, a, b)
        self.refused("not one of the paths", "check", "--ack", "sensitive=" + a, b)
        self.refused("unknown", "check", "--ack", "everything", a)

    def test_protected_folders_count_where_they_really_are(self):
        real, link = self.make("dotfiles"), J(self.src, "link to it")
        sc.OS.make_link(real, link)
        self.assertTrue(any(sc.OS.same(p, real) for p in sc.with_targets([link])))

    def test_quarantine_on_a_disk_that_got_another_name(self):
        d = self.make()
        self.ok("quarantine", "--dest", self.q, "--apply", d)
        os.rename(self.q, self.q + "-renamed")
        mf, = glob.glob(J(glob.escape(self.q + "-renamed"), "*", "manifest.json"))
        self.ok("restore", mf, "--apply")
        self.assertEqual(read(J(d, "a.bin")), b"x" * 3000000)

    def test_manifest_of_the_first_version_still_works(self):
        d = self.make()
        self.ok("quarantine", "--dest", self.q, "--apply", d)
        mf, = self.manifest()
        man = sc.load_json(mf)
        for key in ("version", "system"):
            del man[key]
        for key in ("kind", "size", "original_while_removing"):
            del man["items"][0][key]
        sc.save_json(mf, man)
        sums = J(os.path.dirname(mf), "001", "sha256.json")
        sc.save_json(sums, sc.without_attributes(sc.load_json(sums)))
        self.ok("restore", mf, "--apply")
        self.assertEqual(read(J(d, "a.bin")), b"x" * 3000000)

    # ----- macOS only -----
    @unittest.skipUnless(MAC, "macOS")
    def test_mac_other_spellings_and_other_home(self):
        d = self.make()
        self.ok("check", d)
        self.refused("another spelling", "check", "/.nofollow" + d)
        self.refused("another spelling", "check", d.upper())
        for p in (J(HOME, ".ssh"), J(HOME, "Library", "Keychains"), J(HOME, "Desktop")):
            code, out = run("check", p, env={"HOME": self.tmp})
            self.assertIn("BLOCKED", out)

    @unittest.skipUnless(MAC, "macOS")
    def test_mac_attached_disk_image_is_in_use(self):
        d = self.make("images")
        subprocess.run(["hdiutil", "create", "-quiet", "-type", "SPARSE", "-size", "10m", "-fs", "HFS+", J(d, "work.sparseimage")], check=True)
        age(d)
        self.ok("check", d)
        mnt = J(self.src, "mounted")
        os.mkdir(mnt)
        subprocess.run(["hdiutil", "attach", "-quiet", "-nobrowse", "-mountpoint", mnt, J(d, "work.sparseimage")], check=True)
        try:
            age(d)
            self.refused("attached disk image", "check", d)
        finally:
            subprocess.run(["hdiutil", "detach", "-quiet", mnt], check=True)

    @unittest.skipUnless(MAC, "macOS")
    def test_mac_backslash_in_a_name_does_not_hide_use(self):
        d = self.make("back\\slash")
        self.ok("check", d)
        with open(J(d, "a.bin")):
            self.refused("in use", "check", d)

    @unittest.skipUnless(MAC, "macOS")
    def test_mac_attributes_are_kept_and_compared(self):
        d = self.make()
        f = J(d, "a.bin")
        subprocess.run(["xattr", "-w", "com.apple.metadata:kMDItemFinderComment", "my note", f], check=True)
        subprocess.run(["xattr", "-w", "com.apple.ResourceFork", "fork", f], check=True)
        subprocess.run(["xattr", "-w", "user.tag", "x", d], check=True)
        age(d)
        before = sc.contents(d)
        self.assertIn("attributes=", before["a.bin"][2])
        code, out = run("quarantine", "--dest", self.q, "--apply", d, env={"DITTONORSRC": "1"})
        self.assertEqual(code, 0, out)
        self.ok("restore", self.manifest()[0], "--apply")
        self.assertEqual(sc.contents(d), before)
        self.after_copy(lambda s, t: subprocess.run(["xattr", "-d", "com.apple.ResourceFork", J(t, "a.bin")], check=True))
        with self.assertRaisesRegex(RuntimeError, "differs"):
            sc.copy_verified(d, J(self.q, "x"))

    @unittest.skipUnless(MAC, "macOS")
    def test_mac_exfat_disk_there_and_back(self):
        img, mnt = J(self.tmp, "exfat.sparseimage"), J(self.tmp, "exfat")
        os.mkdir(mnt)
        subprocess.run(["hdiutil", "create", "-quiet", "-type", "SPARSE", "-size", "40g", "-fs", "ExFAT", "-volname", "SCEXFAT", img], check=True)
        subprocess.run(["hdiutil", "attach", "-quiet", "-nobrowse", "-mountpoint", mnt, img], check=True)
        try:
            d = self.make()
            subprocess.run(["xattr", "-w", "user.tag", "x", J(d, "a.bin")], check=True)
            before = sc.contents(d)
            self.ok("quarantine", "--dest", J(mnt, "q"), "--apply", d)
            self.assertFalse(sc.exists(d))
            mf, = glob.glob(J(mnt, "q", "*", "manifest.json"))
            self.ok("restore", mf, "--apply")
            self.assertEqual(sc.contents(d), before)
            # and from that disk to another one
            on = J(mnt, "some work")
            shutil.copytree(d, on)
            age(on)
            self.ok("relocate", on, "--to", J(self.vol, "from exfat"), "--manifest-dir", self.q, "--ack", "location", "--ack", "recent", "--apply")
            self.assertEqual([n for n in os.listdir(mnt) if "work" in n or "safeclean" in n], [])
            self.assertEqual(read(J(self.vol, "from exfat", "a.bin")), b"x" * 3000000)
        finally:
            subprocess.run(["hdiutil", "detach", "-quiet", "-force", mnt], check=True)

    @unittest.skipUnless(MAC, "macOS")
    def test_mac_targets_that_free_or_keep_nothing(self):
        self.assertTrue(sc.OS.same_space("/", "/System/Volumes/Data"))
        self.assertFalse(sc.OS.same_space("/", self.vol))
        self.assertIsNone(sc.OS.unfit_target(self.vol))

    @unittest.skipUnless(MAC, "macOS")
    def test_mac_links_and_special_files(self):
        d = self.make()
        os.symlink("a.bin", J(d, "in"))
        os.symlink(HOME, J(d, "out"))
        age(d)
        self.ok("quarantine", "--dest", self.q, "--apply", d)
        self.assertTrue(os.path.isdir(HOME))
        self.ok("restore", self.manifest()[0], "--apply")
        self.assertEqual(os.readlink(J(d, "out")), HOME)
        d = self.make("fifo")
        os.mkfifo(J(d, "pipe"))
        self.refused("socket, pipe", "check", d)

    @unittest.skipUnless(MAC, "macOS")
    def test_mac_locked_content_is_blocked(self):
        d = self.make("readonly")
        os.chmod(J(d, "sub 子"), 0o555)
        self.refused("read-only", "check", d)
        os.chmod(J(d, "sub 子"), 0o755)
        os.chflags(J(d, "a.bin"), 0x2)
        try:
            self.refused("locked", "check", d)
        finally:
            os.chflags(J(d, "a.bin"), 0)
        self.ok("check", d)

    @unittest.skipUnless(MAC, "macOS")
    def test_mac_size_goes_on_after_an_unreadable_folder(self):
        d = self.make("closed")
        os.chmod(J(d, "sub 子"), 0)
        try:
            self.assertIn("1 folders could not be read", self.ok("size", d))
            self.refused("cannot read all of it", "check", d)
        finally:
            os.chmod(J(d, "sub 子"), 0o755)

    @unittest.skipUnless(MAC, "macOS")
    def test_mac_unreadable_list_of_open_files_stops(self):
        fake = type("S", (), dict(run=staticmethod(lambda *a, **k: type("R", (), {"stdout": b"", "returncode": 0})), PIPE=None, DEVNULL=None))
        patch(self, sc, "subprocess", fake)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            sc.OS.snapshot()

    @unittest.skipUnless(MAC, "macOS")
    def test_mac_clones_are_not_counted_as_real_space(self):
        d = self.make("clone", {"big": os.urandom(8 << 20)})
        subprocess.run(["/bin/cp", "-c", J(d, "big"), J(d, "copy")], check=True)
        i = sc.measure(d)
        self.assertGreaterEqual(i["alloc"], 16 << 20)
        self.assertLess(i["own"], 4 << 20)

    # ----- Windows only -----
    def round_trip(self, d):
        before = sc.contents(d)
        self.ok("quarantine", "--dest", self.q, "--ack", "recent", "--apply", d)  # a link's own date is today
        self.assertFalse(sc.exists(d))
        self.ok("restore", self.manifest()[-1], "--apply")
        self.assertEqual(sc.contents(d), before)

    @unittest.skipUnless(WIN, "Windows")
    def test_win_junction_is_moved_as_a_link_and_its_target_stays(self):
        d, other = self.make(), self.make("precious", {"keep.txt": b"do not lose me"})
        sc.OS.make_link(other, J(d, "junction"))
        self.assertEqual(read(J(d, "junction", "keep.txt")), b"do not lose me")
        age(d)
        self.round_trip(d)
        self.assertEqual(read(J(other, "keep.txt")), b"do not lose me")
        self.assertTrue(sc.OS.same(sc.OS.link_target(J(d, "junction")), other))

    @unittest.skipUnless(WIN, "Windows")
    def test_win_readonly_hidden_streams_and_long_names(self):
        d = self.make()
        write(J(d, "a.bin") + ":Zone.Identifier", b"[ZoneTransfer]\r\nZoneId=3\r\n")
        deep = J(d, *["a rather long folder name %02d" % i for i in range(12)])
        os.makedirs(X(deep))
        write(J(deep, "deep.txt"), b"deep")
        write(J(d, "ends with dot."), b"1")
        write(J(d, "emoji 🎉"), b"2")
        write(J(d, "half \ud83d"), b"3")
        age(d)
        subprocess.run(["attrib", "+R", "+H", J(d, "-rf")], check=True)
        self.assertGreater(len(deep), 300)
        self.round_trip(d)
        self.assertEqual(read(J(d, "a.bin") + ":Zone.Identifier")[:14], b"[ZoneTransfer]")
        self.assertEqual(sc.OS.entry(J(d, "-rf")).mode & 0x3, 0x3)

    @unittest.skipUnless(WIN, "Windows")
    def test_win_other_spellings_are_refused(self):
        d = self.make("a folder with a long name")
        import ctypes
        buf = ctypes.create_unicode_buffer(1000)
        ctypes.windll.kernel32.GetShortPathNameW(d, buf, 1000)
        if "~" in os.path.basename(buf.value):  # a drive may have short names switched off
            self.refused("another spelling", "check", buf.value)
        free = next(c for c in "ZYXWVQ" if not os.path.exists(c + ":\\"))
        subprocess.run(["subst", free + ":", self.src], check=True)
        try:
            self.refused("real path", "check", free + ":\\" + os.path.basename(d))
        finally:
            subprocess.run(["subst", free + ":", "/D"], check=True)
        self.ok("check", d.replace("\\", "/"))
        self.ok("check", d.upper())

    @unittest.skipUnless(WIN, "Windows")
    def test_win_shared_handle_stops_the_removal(self):
        d = self.make()
        fp = sc.fingerprint(d)
        h = sc.OS.open(J(d, "a.bin"), 0x80000000, 7, 0)  # shared for everything, so the probe cannot see it
        try:
            with self.assertRaises((RuntimeError, OSError)):
                sc.remove_original(d, fp)
        finally:
            sc.OS.k.CloseHandle(h)
        self.assertEqual(os.listdir(self.src), [os.path.basename(d)])
        self.assertEqual(sc.fingerprint(d), fp)

    @unittest.skipUnless(WIN, "Windows")
    def test_win_running_program_is_noticed(self):
        d = self.make()
        exe = J(d, "sleeper.exe")
        shutil.copy(J(os.environ["SystemRoot"], "System32", "PING.EXE"), exe)
        age(d)
        p = subprocess.Popen([exe, "-n", "60", "127.0.0.1"], stdout=subprocess.DEVNULL, cwd=self.tmp)
        try:
            time.sleep(1)
            self.assertIn("sleeper.exe", self.refused("in use", "check", d))
        finally:
            p.kill()
            p.wait()

    @unittest.skipUnless(WIN, "Windows")
    def test_win_mapped_file_stops_the_removal(self):
        """A program may map a file and close its handle; then only the mapping is left."""
        d = self.make()
        fp = sc.fingerprint(d)
        with open(J(d, "a.bin"), "r+b") as f:
            m = mmap.mmap(f.fileno(), 0)
        try:
            with self.assertRaises((RuntimeError, OSError)):
                sc.remove_original(d, fp)
            self.assertEqual(len(m[:]), 3000000)
        finally:
            m.close()
        self.assertEqual(sc.fingerprint(d), fp)

    @unittest.skipUnless(WIN, "Windows")
    def test_win_readonly_hard_link_outside_stays_readonly(self):
        d, out = self.make(), J(self.src, "outside.bin")
        os.link(J(d, "a.bin"), out)
        subprocess.run(["attrib", "+R", out], check=True)
        self.ok("quarantine", "--dest", self.q, "--apply", d)
        self.assertEqual(sc.OS.entry(out).mode & 1, 1)
        self.assertEqual(os.path.getsize(out), 3000000)

    @unittest.skipUnless(WIN, "Windows")
    def test_win_restored_item_has_the_permissions_of_its_folder(self):
        d = self.make()
        self.ok("quarantine", "--dest", self.q, "--apply", d)
        self.ok("restore", self.manifest()[0], "--apply")
        out = subprocess.run(["icacls", d], stdout=subprocess.PIPE).stdout.decode("mbcs", "replace")
        self.assertIn("(I)", out)
        self.assertNotIn(":(OI)(CI)(F)", out)

    @unittest.skipUnless(WIN, "Windows")
    def test_win_copy_is_private(self):
        self.ok("quarantine", "--dest", self.q, "--apply", self.make())
        stored = sc.load_json(self.manifest()[0])["items"][0]["stored"]
        out = subprocess.run(["icacls", J(stored, "a.bin")], stdout=subprocess.PIPE).stdout.decode("mbcs", "replace")
        self.assertEqual(out.count(":(I)(F)"), 3, out)

    @unittest.skipUnless(WIN, "Windows")
    def test_win_locks(self):
        d = self.make()
        subprocess.run(["icacls", J(d, "a.bin"), "/deny", os.environ["USERNAME"] + ":(DE)"], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["icacls", d, "/deny", os.environ["USERNAME"] + ":(DC)"], check=True, stdout=subprocess.DEVNULL)
        try:
            self.refused("no permission to remove", "check", d)
        finally:
            subprocess.run(["icacls", d, "/reset", "/T"], check=True, stdout=subprocess.DEVNULL)

    @unittest.skipUnless(WIN, "Windows")
    def test_win_symbolic_link_is_kept_or_refused_whole(self):
        d = self.make()
        try:
            os.symlink("a.bin", J(d, "relative"))
            os.symlink(HOME, J(d, "far"), target_is_directory=True)
        except OSError:
            self.skipTest("symbolic links need Developer Mode")
        age(d)
        self.round_trip(d)
        self.assertTrue(os.path.isdir(HOME))

    @unittest.skipUnless(WIN, "Windows")
    def test_win_git_repository_with_readonly_objects(self):
        d = self.make("repo", {".git/HEAD": b"ref", ".git/objects/ab/cdef": b"blob", "src/a.c": b"int x;"})
        subprocess.run(["attrib", "+R", J(d, ".git", "objects", "ab", "cdef")], check=True)
        before = sc.contents(d)
        self.ok("quarantine", "--dest", self.q, "--ack", "git", "--apply", d)
        self.assertFalse(os.path.exists(d))
        self.ok("restore", self.manifest()[0], "--apply")
        self.assertEqual(sc.contents(d), before)
        self.assertEqual(sc.OS.entry(J(d, ".git", "objects", "ab", "cdef")).mode & 1, 1)

    @unittest.skipUnless(WIN, "Windows")
    def test_win_names_that_differ_only_in_case_are_not_merged(self):
        d = self.make("case", {"x/keep": b"1"})
        if subprocess.run(["fsutil", "file", "setCaseSensitiveInfo", J(d, "x"), "enable"], stdout=subprocess.DEVNULL).returncode:
            self.skipTest("case-sensitive folders are not available")
        write(J(d, "x", "Name"), b"upper")
        write(J(d, "x", "name"), b"lower")
        if len(os.listdir(J(d, "x"))) != 3:
            self.skipTest("case-sensitive folders are not available")
        age(d)
        self.refused("STOPPED", "quarantine", "--dest", self.q, "--apply", d)
        self.assertEqual((read(J(d, "x", "Name")), read(J(d, "x", "name"))), (b"upper", b"lower"))

    @unittest.skipUnless(WIN, "Windows")
    def test_win_cloud_and_unknown_items_are_blocked(self):
        d = self.make()
        real = sc.OS.entry

        def cloudy(p):
            e = real(p)
            if p.endswith("b.txt"):
                e.bad = "has its content in the cloud, not on this disk"
            return e
        patch(self, sc.OS, "entry", cloudy)
        self.assertIn("in the cloud", sc.check(d, [])[1][0])


if __name__ == "__main__":
    unittest.main(verbosity=1)
