#!/usr/bin/env python3
"""Self-contained tests: python3 -I tests/test_safeclean.py

Works on made-up files in a new temporary folder, and on a small disk image that is created and
ejected by the test, as the "other volume". Real folders of yours are only ever passed to `check`,
which changes nothing.
"""
import contextlib, glob, importlib.util, io, json, os, shutil, subprocess, sys, tempfile, time, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(ROOT, "scripts", "safeclean.py")
HOME = os.path.realpath(os.path.expanduser("~"))
OLD = time.time() - 5 * 86400
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("safeclean", TOOL)
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)


def run(*args):
    r = subprocess.run([sys.executable, "-I", TOOL, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return r.returncode, r.stdout.decode("utf-8", "replace")


def age(root):
    for d, ds, fs in os.walk(root, topdown=False):
        for x in fs + ds:
            os.utime(os.path.join(d, x), (OLD, OLD), follow_symlinks=False)
    os.utime(root, (OLD, OLD))


class Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="safeclean-test-", dir="/private/tmp"))
        cls.vol = os.path.join(cls.tmp, "volume")
        os.mkdir(cls.vol)
        img = os.path.join(cls.tmp, "disk.sparseimage")
        subprocess.run(["hdiutil", "create", "-quiet", "-type", "SPARSE", "-size", "40g", "-fs", "APFS",
                        "-volname", "safeclean-test", img], check=True)
        subprocess.run(["hdiutil", "attach", "-quiet", "-nobrowse", "-mountpoint", cls.vol, img], check=True)

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["hdiutil", "detach", "-quiet", "-force", cls.vol], check=True)
        assert cls.tmp.startswith("/private/tmp/safeclean-test-") and not os.path.ismount(cls.vol)
        shutil.rmtree(cls.tmp)

    def setUp(self):
        self.src = os.path.join(self.tmp, "src-" + self.id().split(".")[-1])
        self.q = os.path.join(self.vol, "q-" + self.id().split(".")[-1])

    def make(self, name="some folder 空格", files=None):
        root = os.path.join(self.src, name)
        for k, v in (files or {"a.bin": b"x" * 3000000, "sub 子/b.txt": b"hello", "-rf": b"dash"}).items():
            p = os.path.join(root, k)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(v)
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
        return glob.glob(self.q + "/*/manifest.json")

    # ----- what must never pass -----
    def test_dangerous_paths_are_blocked(self):
        for p in ["/", "/Users", HOME, HOME + "/", HOME + "/Library", HOME + "/Desktop", HOME + "/Documents",
                  HOME + "/Library/Application Support", HOME + "/Library/Caches", "/Applications", "/Volumes",
                  "/private/tmp", "/private/var/folders", "/System/Library", "/Library/Developer", "/usr/local",
                  "/tmp", "/etc", self.vol, HOME + "/.ssh", HOME + "/.ssh/id_rsa", HOME + "/Library/Keychains",
                  HOME.upper() + "/DESKTOP", HOME + "/../" + os.path.basename(HOME), HOME + "//Desktop", HOME + "/Desktop ",
                  HOME + "/*", "~", "~/", "~/Desktop", "$HOME", ".", "./x", "-rf", "*", "x\n/y"]:
            with self.subTest(path=p):
                self.refused("BLOCKED", "check", "--", p)
        self.refused("empty path", "check", "--", "")

    def test_links_are_blocked(self):
        d = self.make()
        os.symlink(d, self.src + "/link")
        self.refused("symbolic link", "check", self.src + "/link")
        self.refused("through a link", "check", self.src + "/link/sub 子")

    def test_in_use_is_blocked(self):
        d = self.make()
        with open(d + "/a.bin"):
            self.refused("in use", "check", d)
        self.ok("check", d)
        p = subprocess.Popen(["/bin/sleep", "60"], cwd=d)
        try:
            time.sleep(0.5)
            self.refused("in use", "check", d)
        finally:
            p.kill()
            p.wait()

    def test_special_content_is_blocked(self):
        d = self.make("fifo")
        os.mkfifo(d + "/pipe")
        self.refused("socket, pipe", "check", d)
        self.refused("media library", "check", self.make("lib", {"My.photoslibrary/x": b"1"}))

    def test_locked_content_is_blocked(self):
        d = self.make("readonly")
        os.chmod(d + "/sub 子", 0o555)
        self.refused("read-only", "check", d)
        os.chmod(d + "/sub 子", 0o755)
        os.chflags(d + "/a.bin", 0x2)
        try:
            self.refused("locked", "check", d)
        finally:
            os.chflags(d + "/a.bin", 0)
        self.ok("check", d)

    def test_size_goes_on_after_an_unreadable_folder(self):
        d = self.make("closed")
        os.chmod(d + "/sub 子", 0)
        try:
            self.assertIn("1 folders could not be read", self.ok("size", d))
            self.refused("cannot read all of it", "check", d)
        finally:
            os.chmod(d + "/sub 子", 0o755)

    # ----- what needs the user -----
    def test_judgement_calls_ask(self):
        self.refused("git repositories", "check", self.make("repo", {".git/HEAD": b"1"}))
        self.refused("sensitive", "check", self.make("keys", {".env": b"1"}))
        self.ok("check", "--ack", "sensitive", self.make("keys2", {".env": b"1"}))
        d = self.make("fresh")
        os.utime(d + "/a.bin")
        self.refused("recent", "check", d)
        d = self.make("only copy")
        self.ok("check", d)  # a temporary folder needs no question ...
        zones = sc.CACHE_ZONES
        self.addCleanup(setattr, sc, "CACHE_ZONES", zones)
        sc.CACHE_ZONES = []  # ... the same folder anywhere else does
        hard, ask, _ = sc.check(d, [])
        self.assertEqual((hard, [c for c, _ in ask]), ([], ["location"]))

    # ----- moving -----
    def test_dry_run_is_the_default(self):
        d = self.make()
        self.assertIn("DRY RUN", self.ok("quarantine", "--dest", self.q, d))
        self.assertTrue(os.path.exists(d + "/a.bin"))
        self.assertFalse(os.path.exists(self.q))

    def test_quarantine_and_restore(self):
        d = self.make()
        os.symlink("a.bin", d + "/in")
        os.symlink(HOME, d + "/out")
        age(d)
        self.ok("quarantine", "--dest", self.q, "--apply", d)
        self.assertFalse(os.path.lexists(d))
        self.assertEqual(os.listdir(self.src), [])
        self.assertTrue(os.path.isdir(HOME))
        mf, = self.manifest()
        with open(mf, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["items"][0]["state"], "moved")
        self.assertIn("would restore", self.ok("restore", mf))
        self.assertFalse(os.path.lexists(d))
        self.ok("restore", mf, "--apply")
        with open(d + "/a.bin", "rb") as f:
            self.assertEqual(f.read(), b"x" * 3000000)
        self.assertEqual(os.readlink(d + "/out"), HOME)
        self.assertEqual(os.listdir(self.src), [os.path.basename(d)])
        self.refused("not be overwritten", "restore", mf, "--apply")

    def test_one_bad_item_stops_everything(self):
        a, b = self.make("a"), self.make("b")
        os.utime(b + "/a.bin")
        self.refused("nothing was changed", "quarantine", "--dest", self.q, "--apply", a, b)
        self.refused("overlap", "quarantine", "--dest", self.q, "--apply", a, a + "/sub 子")
        self.refused("same volume", "quarantine", "--dest", self.src + "/q", "--apply", a)
        self.assertTrue(os.path.exists(a + "/a.bin") and os.path.exists(b + "/a.bin"))
        self.assertFalse(os.path.exists(self.q))

    def test_relocate_with_link_and_back(self):
        d, new = self.make(), self.vol + "/new home 新"
        os.mkdir(self.vol + "/taken")
        self.refused("not be overwritten", "relocate", d, "--to", self.vol + "/taken", "--manifest-dir", self.q, "--apply")
        self.refused("wildcard", "relocate", d, "--to", new + "/../x", "--manifest-dir", self.q, "--apply")
        self.refused("same volume as --manifest-dir", "relocate", d, "--to", self.src + "/y", "--manifest-dir", self.q, "--apply")
        self.assertTrue(os.path.exists(d + "/a.bin"))
        self.ok("relocate", d, "--to", new, "--manifest-dir", self.q, "--link", "--apply")
        self.assertEqual(os.readlink(d), new)
        self.assertTrue(os.path.exists(d + "/a.bin"))
        with open(new + "/a.bin", "ab") as f:
            f.write(b"edited")
        mf, = self.manifest()
        self.assertIn("changed after", self.ok("restore", mf, "--apply"))
        self.assertFalse(os.path.islink(d))
        self.assertEqual(os.path.getsize(d + "/a.bin"), 3000006)

    # ----- when something goes wrong half-way, the original must survive -----
    def broken_ditto(self, action):
        real = subprocess.run

        def fake(cmd, **kw):
            r = real(cmd, **kw)
            if cmd[0] == "/usr/bin/ditto":
                action(cmd[1], cmd[2])
            return r
        sc.subprocess = type("S", (), dict(run=staticmethod(fake), PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL))
        self.addCleanup(setattr, sc, "subprocess", subprocess)

    def scribble(self, path):
        with open(path, "r+b") as f:
            f.write(b"Z")

    def test_bad_copy_is_noticed(self):
        d = self.make()
        self.broken_ditto(lambda s, t: self.scribble(t + "/a.bin"))
        with self.assertRaisesRegex(RuntimeError, "differs"):
            sc.copy_verified(d, self.q + "/x")
        self.assertTrue(os.path.exists(d + "/a.bin"))

    def test_write_during_copy_is_noticed(self):
        d = self.make()
        self.broken_ditto(lambda s, t: self.scribble(s + "/-rf"))
        with self.assertRaises(RuntimeError):
            sc.copy_verified(d, self.q + "/x")

    def test_write_after_copy_is_noticed(self):
        d = self.make()
        fp = sc.fingerprint(d)
        self.scribble(d + "/-rf")
        with self.assertRaisesRegex(RuntimeError, "changed after"):
            sc.remove_original(d, fp)
        self.assertTrue(os.path.exists(d + "/a.bin"))

    def test_write_at_the_last_moment_gives_the_name_back(self):
        d = self.make()
        fp, real = sc.fingerprint(d), sc.rename_new

        def late(a, b):
            real(a, b)
            if "safeclean-removing" in b:
                self.scribble(b + "/-rf")
        sc.rename_new = late
        self.addCleanup(setattr, sc, "rename_new", real)
        with self.assertRaisesRegex(RuntimeError, "last moment"):
            sc.remove_original(d, fp)
        self.assertEqual(os.listdir(self.src), [os.path.basename(d)])
        self.assertTrue(os.path.exists(d + "/a.bin"))

    def test_failed_flush_stops(self):
        d, real = self.make(), sc.flush_volume
        sc.flush_volume = lambda p: (_ for _ in ()).throw(RuntimeError("could not flush"))
        self.addCleanup(setattr, sc, "flush_volume", real)
        with self.assertRaisesRegex(RuntimeError, "flush"):
            sc.copy_verified(d, self.q + "/x")
        self.assertTrue(os.path.exists(d + "/a.bin"))

    def test_rename_never_replaces(self):
        a, b = self.make("a"), self.make("b")
        with self.assertRaises(OSError):
            sc.rename_new(a + "/a.bin", b + "/a.bin")

    def test_unreadable_list_of_open_files_stops(self):
        real = sc.subprocess
        sc.subprocess = type("S", (), dict(run=staticmethod(lambda *a, **k: type("R", (), {"stdout": b""})),
                                           PIPE=None, DEVNULL=None))
        self.addCleanup(setattr, sc, "subprocess", real)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            sc.open_files()

    def test_clones_are_not_counted_as_real_space(self):
        d = self.make("clone", {"big": os.urandom(8 << 20)})
        subprocess.run(["/bin/cp", "-c", d + "/big", d + "/copy"], check=True)
        i = sc.measure(d)
        self.assertGreaterEqual(i["alloc"], 16 << 20)
        self.assertLess(i["private"], 4 << 20)


if __name__ == "__main__":
    unittest.main(verbosity=1)
