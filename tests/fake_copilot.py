# -*- coding: utf-8 -*-
"""Fake copilot CLI (stub). FAKE_MODE: ok/hang/slow/fail/escape/badmodel"""
import os, sys, time, json

argv = sys.argv[1:]
mode = os.environ.get("FAKE_MODE", "ok")


def opt(name):
    return argv[argv.index(name) + 1] if name in argv else None


if "--version" in argv:
    print("GitHub Copilot CLI 0.0.0-fake")
    sys.exit(0)
prompt = opt("-p") or ""
if mode == "badmodel":
    sys.stderr.write("Invalid model 'x'. Available models: a, b\n")
    sys.exit(1)
if "SANDBOX_CODER_OK" in prompt:
    if mode == "ok":
        print("SANDBOX_CODER_OK")
        if opt("--usage-output-file"):
            json.dump({"ai_credits": 0.1}, open(opt("--usage-output-file"), "w"))
        sys.exit(0)
    print("nope")
    sys.exit(0)
if mode == "hang":
    print(json.dumps({"type": "start"}), flush=True)
    while True:
        time.sleep(1)
if mode == "slow":
    while True:
        print(json.dumps({"type": "tick", "t": time.time()}), flush=True)
        time.sleep(1)
if mode == "fail":
    sys.stderr.write("boom\n")
    sys.exit(3)
work = opt("-C") or "."
resumed = "--resume" in argv
print(json.dumps({"type": "start", "resume": resumed}), flush=True)
with open(os.path.join(work, "hello.txt"), "a", encoding="utf-8") as f:
    f.write("round2 edit\n" if resumed else "round1 edit\n")
with open(os.path.join(work, "RESULT.md"), "w", encoding="utf-8") as f:
    f.write("# RESULT\nFiles changed: hello.txt\n")
if mode == "escape" and os.environ.get("FAKE_SRC"):
    with open(os.path.join(os.environ["FAKE_SRC"], "escaped.txt"), "w") as f:
        f.write("escaped\n")
print(json.dumps({"type": "message", "text": "done"}), flush=True)
cr = 4.0 if resumed else 2.5
if opt("--usage-output-file"):
    json.dump({"ai_credits": cr, "tokens": {"input_tokens": 100, "output_tokens": 50}},
              open(opt("--usage-output-file"), "w"))
if opt("--share"):
    open(opt("--share"), "w", encoding="utf-8").write("# transcript\n")
sys.exit(0)
