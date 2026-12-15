"""`python -m checks` — invariants, explored orders, and planted-bug tests."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ.setdefault("CHANNEL_HOME", os.path.join(ROOT, "channels", "example"))


def main():
    from checks.harness import Tally
    from checks.measure import run as measure
    from checks.planted import run as planted
    out = Tally()
    print("verify-with-math")
    measure(out)
    print("planted-bug tests")
    planted(out)
    passed = sum(1 for _n, _num, status, _d in out.rows if status == "PASS")
    known = sum(1 for _n, _num, status, _d in out.rows if status == "KNOWN")
    failed = sum(1 for _n, _num, status, _d in out.rows if status == "FAIL")
    print(f"total: {passed} PASS, {known} KNOWN, {failed} FAIL")
    return 1 if out.bad else 0


if __name__ == "__main__":
    sys.exit(main())
