#!/usr/bin/env python3
"""Helper for tests that need a real power cut (for example a virtual machine that is reset).

  stress.py make   DIR [FILES] [KIB]   fill the new folder DIR with random files, dated five days ago,
                                       and write DIR.truth.json beside it
  stress.py verify DIR QUARANTINE      after the cut: the original must be complete under its name,
                                       or a complete copy must be in QUARANTINE
  stress.py small  ARGS…               safeclean.py ARGS… for a target with less than 20 GB
  stress.py slow   DIR QUARANTINE      quarantine DIR with the removal slowed down, to have time to
                                       cut the power in the middle of it; prints NOW at a third of it
"""
import glob, importlib.util, json, os, random, sys, time

sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("safeclean", os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "safeclean.py"))
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)


def make(root, files=2000, kib=200):
    os.mkdir(root)
    for i in range(files):
        d = os.path.join(root, "d%02d" % (i % 40), "e%d" % (i % 3))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "%05d.bin" % i), "wb") as f:
            f.write(os.urandom(random.randrange(0, 2 * kib * 1024)))
    old = time.time() - 5 * 86400
    for p, _ in reversed(list(sc.walk(root))):
        os.utime(sc.OS.x(p), (old, old))
    sc.OS.flush(root)
    sc.save_json(root + ".truth.json", sc.contents(root))
    print("made", sc.gib(sc.measure(root)["alloc"]))


def verify(root, quarantine):
    truth = sc.load_json(root + ".truth.json")

    def whole(path):
        try:
            return json.loads(json.dumps(sc.contents(path))) == truth
        except OSError:
            return False
    original = sc.exists(root)
    if original and whole(root):
        print("SAFE: the original is complete")
        return 0
    for mf in glob.glob(os.path.join(glob.escape(quarantine), "*", "manifest.json")):
        for r in sc.load_json(mf)["items"]:
            if r["original"] == root and sc.exists(r["stored"]) and whole(r["stored"]):
                print("SAFE: a complete copy exists, state %r, original %s" % (
                    r["state"], "DAMAGED under its name" if original else "gone"))
                return 1 if original else 0
    print("LOST")
    return 1


def small(args):
    sc.KEEP_FREE = 0
    sys.argv = ["safeclean"] + args
    sc.main()


def slow(root, quarantine):
    real, count, total = sc.OS.unlink, [0], len(list(sc.walk(root)))

    def unlink(path, kind, mode):
        count[0] += 1
        if count[0] == total // 3:
            print("NOW", flush=True)
        time.sleep(0.002)
        real(path, kind, mode)
    sc.OS.unlink = unlink
    sys.argv = ["safeclean", "quarantine", "--dest", quarantine, "--apply", root]
    sc.main()


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["make"]:
        make(os.path.abspath(a[1]), *map(int, a[2:]))
    elif a[:1] == ["slow"]:
        slow(os.path.abspath(a[1]), os.path.abspath(a[2]))
    elif a[:1] == ["small"]:
        small(a[1:])
    elif a[:1] == ["verify"]:
        sys.exit(verify(os.path.abspath(a[1]), os.path.abspath(a[2])))
    else:
        sys.exit(__doc__)
