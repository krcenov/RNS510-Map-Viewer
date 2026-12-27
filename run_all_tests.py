"""Run every test suite in one go and print one summary.

    python run_all_tests.py            # all suites
    python run_all_tests.py fw parcel  # only some (parcel, native, viewer, fw)

The suites run one after another in this one process, in one window and
on one load of the disc (the firmware-menu part starts a fresh viewer in the
same window):
  parcel  test_parcel_reader  readers and firmware decoding, no window
  native  test_native         the native core (C++) against the Python it replaced
  viewer  test_map_viewer     map data, map drawing, address entry
  fw      test_fw_menus       the firmware menus
A failing suite does not stop the others.
"""
import sys
import threading
import time
import traceback


def _parcel(shared):
    import test_parcel_reader
    test_parcel_reader.main([])


def _native(shared):
    import test_native
    test_native.main([])


def _viewer(shared):
    import test_map_viewer
    test_map_viewer.main(shared)


def _fw(shared):
    import test_fw_menus
    test_fw_menus.main(shared)


def _close(shared):
    data, root = shared.pop("data", None), shared.pop("root", None)
    if data is not None:
        data.close()
    if root is not None:
        try:
            root.destroy()
        except Exception:
            pass


class _StatusWindow:
    """Stdout tee: until the viewer is built in the window, the window shows
    the latest line the tests printed (which check is running)."""

    def __init__(self, out, root, label):
        self.out, self.root, self.label = out, root, label
        self.buf = ""

    def write(self, s):
        self.out.write(s)
        self.buf += s
        if "\n" not in self.buf or threading.current_thread() is not threading.main_thread():
            return len(s)
        lines = [l for l in self.buf.splitlines() if l.strip()]
        self.buf = ""
        try:
            if lines and self.label.winfo_exists():
                self.label.config(text=lines[-1][:300])
                self.root.update()
        except Exception:
            pass
        return len(s)

    def flush(self):
        self.out.flush()


def _open_window(shared):
    import tkinter as tk
    root = tk.Tk()
    root.title("Testing")
    root.geometry("1880x1000+10+10")
    root.configure(bg="#101418")
    label = tk.Label(root, text="Starting the tests...", bg="#101418", fg="#e8e8e8",
                     font=("Segoe UI", 14), wraplength=1500, justify="left")
    label.pack(expand=True)
    root.update()
    shared["root"] = root
    return _StatusWindow(sys.stdout, root, label)


SUITES = [("parcel", _parcel), ("native", _native), ("viewer", _viewer), ("fw", _fw)]


def main(argv=None):
    wanted = set(argv if argv is not None else sys.argv[1:])
    unknown = wanted - {name for name, _ in SUITES}
    if unknown:
        print("unknown suite(s): %s" % ", ".join(sorted(unknown)))
        return 2
    results = []
    shared = {}           # "root": the window, "data": the loaded disc
    real_stdout = sys.stdout
    sys.stdout = _open_window(shared)
    start = time.time()
    for name, run in SUITES:
        if wanted and name not in wanted:
            continue
        try:
            shared["root"].title("Testing: %s" % name)
        except Exception:
            pass
        print("\n===== %s =====" % name, flush=True)
        t0 = time.time()
        try:
            run(shared)
            ok, err = True, ""
        except SystemExit as e:
            ok, err = e.code in (None, 0), "exit code %r" % e.code
        except BaseException as e:
            traceback.print_exc()
            ok, err = False, "%s: %s" % (type(e).__name__, e)
            if isinstance(e, KeyboardInterrupt):
                results.append((name, ok, time.time() - t0, err))
                break
        results.append((name, ok, time.time() - t0, err))
    _close(shared)
    sys.stdout = real_stdout
    print("\n===== summary (%.0f s) =====" % (time.time() - start))
    for name, ok, secs, err in results:
        print("  %-7s %s  %4.0f s  %s" % (name, "PASS" if ok else "FAIL", secs, "" if ok else err[:200]))
    failed = [name for name, ok, _, _ in results if not ok]
    print("ALL TEST SUITES PASSED" if not failed else "FAILED: %s" % ", ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
