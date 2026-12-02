# -*- coding: utf-8 -*-
"""Run: python -X utf8 tests/run_tests.py  (uses a fake copilot; no real calls)"""
import json, os, shutil, subprocess, sys, tempfile, time

T = os.path.dirname(os.path.abspath(__file__))
SBC = os.path.join(os.path.dirname(T), "sandbox_coder.py")
PY = sys.executable
tmp = tempfile.mkdtemp(prefix="sbctest_")
WR = os.path.join(tmp, "work")
SRC = os.path.join(tmp, "src")
os.makedirs(os.path.join(SRC, "sub"))
os.makedirs(os.path.join(SRC, "node_modules"))
open(os.path.join(SRC, "hello.txt"), "w").write("hi\n")
open(os.path.join(SRC, "sub", "a.py"), "w").write("print(1)\n")
open(os.path.join(SRC, "node_modules", "x.js"), "w").write("x")
TASK = os.path.join(tmp, "task.md")
open(TASK, "w", encoding="utf-8").write("Add a line to hello.txt\n")
FOLLOW = os.path.join(tmp, "f.md")
open(FOLLOW, "w", encoding="utf-8").write("One more line\n")
passed = failed = 0


def sbc(*args, mode="ok"):
    env = dict(os.environ, SANDBOX_CODER_COPILOT_BIN=os.path.join(T, "fake_copilot.cmd" if os.name == "nt" else "fake_copilot.sh"), SANDBOX_CODER_WORK_ROOT=WR,
               FAKE_MODE=mode, FAKE_SRC=SRC)
    if args and args[0] in ("check", "run") and "--model" not in args:
        args = (args[0], "--model", "test-model") + tuple(args[1:])
    r = subprocess.run([PY, "-X", "utf8", SBC, *args], capture_output=True, env=env, timeout=120)
    return r.returncode, r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")


def check(name, cond, info=""):
    global passed, failed
    if cond:
        passed += 1
        print("PASS", name)
    else:
        failed += 1
        print("FAIL", name, info)


def jobsum(out):
    d = [l.split("job dir:")[1].strip() for l in out.splitlines() if l.startswith("job dir:")][0]
    return d, json.load(open(os.path.join(d, "summary.json"), encoding="utf-8"))


def fake_procs():
    # count only fake copilots started from THIS tests folder (other checkouts may run the suite at the same time)
    mark = os.path.join(T, "fake_copilot")
    if os.name == "nt":
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and "
                            "$_.CommandLine.Contains($env:FAKE_MARK) -and $_.ProcessId -ne $PID } | Measure-Object).Count"],
                           capture_output=True, env=dict(os.environ, FAKE_MARK=mark))
        return int(r.stdout.decode().strip() or 0)
    r = subprocess.run(["pgrep", "-f", mark], capture_output=True)
    return len(r.stdout.split())


try:
    rc, o = sbc("check", mode="ok")
    check("check PASS", rc == 0 and "PASS" in o, o)
    rc, o = sbc("check", mode="badmodel")
    rc0, o0 = subprocess.run([PY, "-X", "utf8", SBC, "check"], capture_output=True, env=dict(os.environ, SANDBOX_CODER_WORK_ROOT=WR)).returncode, ""
    check("no model -> refuses", rc0 == 2)
    check("check FAIL shows models", rc != 0 and "FAIL" in o and "Available models: a, b" in o, o)

    rc, o = sbc("run", "--task", TASK, "--src", SRC, "--name", "okjob")
    job, s = jobsum(o)
    patch = open(os.path.join(job, "diff.patch"), encoding="utf-8").read()
    check("run ok exit0", rc == 0 and s["status"] == "ok", o)
    check("diff has edit, no RESULT.md", "round1 edit" in patch and "RESULT.md" not in patch, patch)
    check("RESULT.md copy", s["result_md_present"] and os.path.exists(os.path.join(job, "RESULT.md")))
    check("usage parsed", s["ai_credits"] == 2.5 and s["input_tokens"] == 100 and s["files_changed"] == 1,
          json.dumps(s)[:400])
    check("src untouched, excludes", s["src_untouched"] and not os.path.exists(os.path.join(job, "repo", "node_modules")))
    check("baseline has AGENTS.md", subprocess.run(["git", "show", "HEAD:AGENTS.md"], cwd=os.path.join(job, "repo"),
                                                  capture_output=True).returncode == 0)

    rc, o = sbc("resume", "--job", s["id"], "--msg", FOLLOW)
    job2, s2 = jobsum(o)
    d1 = open(os.path.join(job, "diff_r2.patch"), encoding="utf-8").read()
    dd = open(os.path.join(job, "diff_r2_delta.patch"), encoding="utf-8").read()
    check("resume round 2", rc == 0 and s2["round"] == 2 and s2["ai_credits"] == 6.5, o + json.dumps(s2)[:300])
    check("cumulative has both", "round1 edit" in d1 and "round2 edit" in d1 and "FOLLOWUP" not in d1)
    check("delta only round2", "round2 edit" in dd and "+round1 edit" not in dd and "FOLLOWUP" not in dd, dd)
    rc, o = sbc("list")
    check("list", s["id"] in o, o)

    rc, o = sbc("run", "--task", TASK, "--src", SRC, "--name", "hang", "--idle-min", "0.05", "--timeout-min", "5",
                mode="hang")
    _, s = jobsum(o)
    check("idle kill", rc != 0 and s["status"] == "idle" and s["rounds"][-1]["pid_gone"], o)
    rc, o = sbc("run", "--task", TASK, "--src", SRC, "--name", "slow", "--idle-min", "5", "--timeout-min", "0.05",
                mode="slow")
    _, s = jobsum(o)
    check("timeout kill", rc != 0 and s["status"] == "timeout" and s["rounds"][-1]["pid_gone"], o)
    n = fake_procs()
    for _ in range(10):  # process teardown can lag slightly
        if n == 0:
            break
        time.sleep(0.5)
        n = fake_procs()
    check("no fake_copilot process left", n == 0, str(n))
    rc, o = sbc("run", "--task", TASK, "--src", SRC, "--name", "fail", mode="fail")
    _, s = jobsum(o)
    check("fail nonzero", rc != 0 and s["status"] == "nonzero_exit" and s["exit_code"] == 3, o)
    rc, o = sbc("run", "--task", TASK, "--src", SRC, "--name", "esc", mode="escape")
    _, s = jobsum(o)
    check("escape alert", rc != 0 and s["src_untouched"] is False and "ALERT" in o, o)
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
