# -*- coding: utf-8 -*-
"""copilot-sandbox-coder: hand a coding task to GitHub Copilot CLI and get a diff back.

Copilot works on a COPY of your source folder (never the original); the tool returns
diff.patch / per-round delta / diffstat / RESULT.md / summary.json. Standard library only."""
import argparse, fnmatch, hashlib, json, os, re, shutil, subprocess, sys, tempfile, time, uuid
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULTS = {
    "copilot_bin": "copilot", "model": "", "effort": "high",
    "timeout_min": 40, "idle_min": 10, "max_credits": 300, "work_root": "",
    "max_copy_mb": 200,
    "exclude": [".git", "node_modules", "__pycache__", "*.bak*", "*.pyc", ".venv", "dist", "build"],
}
AGENTS_MD = """# Working rules (follow strictly)

- Work only inside this folder. Do not read or write any file outside it.
- Do not install packages or access the network unless TASK.md explicitly allows it.
- Do not run git commit / push / reset / checkout.
- Do not delete or rewrite files that are not needed for the task.
- After changing code, run the tests named in TASK.md (or the existing tests) and report the results honestly.
- Report a test as passing only if you ran it and saw it pass. If you did not run it, say so.
- When finished, write RESULT.md with: files changed and why / test commands run and their actual results / things you are unsure about / things you did not touch.
"""
CHECK_TIMEOUT_S = 180


def load_config():
    cfg = dict(DEFAULTS)
    p = os.path.join(HERE, "config.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            cfg.update(json.load(f))
    if os.environ.get("SANDBOX_CODER_COPILOT_BIN"):
        cfg["copilot_bin"] = os.environ["SANDBOX_CODER_COPILOT_BIN"]
    if os.environ.get("SANDBOX_CODER_WORK_ROOT"):
        cfg["work_root"] = os.environ["SANDBOX_CODER_WORK_ROOT"]
    if not cfg["work_root"]:
        cfg["work_root"] = os.path.join(tempfile.gettempdir(), "claude-scratch", "sandbox_coder")
    return cfg


def jdump(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def jload(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------- tree hashing / copying ----------
def excluded(name, patterns):
    return any(fnmatch.fnmatch(name, p) for p in patterns)


def walk_files(root, patterns):
    """List of (relative path, absolute path) with excluded patterns removed."""
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not excluded(x, patterns))
        for fn in sorted(files):
            if excluded(fn, patterns):
                continue
            ab = os.path.join(d, fn)
            out.append((os.path.relpath(ab, root).replace("\\", "/"), ab))
    return out


def hash_tree(root, patterns):
    res = {}
    for rel, ab in walk_files(root, patterns):
        h = hashlib.sha256()
        try:
            with open(ab, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            res[rel] = [os.path.getsize(ab), h.hexdigest()]
        except OSError as e:
            res[rel] = [-1, "ERR:%s" % e]
    return res


def copy_tree(src, dst, patterns):
    for rel, ab in walk_files(src, patterns):
        t = os.path.join(dst, rel)
        os.makedirs(os.path.dirname(t), exist_ok=True)
        shutil.copy2(ab, t)


# ---------- git ----------
def git(repo, *args, check=True):
    r = subprocess.run(["git", "-c", "core.quotepath=false", "-c", "core.autocrlf=false", *args],
                       cwd=repo, capture_output=True)
    if check and r.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), r.stderr.decode("utf-8", "replace")))
    return r


def gout(repo, *args):
    return git(repo, *args).stdout.decode("utf-8", "replace").strip()


EXCL_SPEC = [":(exclude)RESULT.md", ":(exclude)FOLLOWUP_*.md"]


def stage_all(repo):
    git(repo, "add", "-A", "--", ".", *EXCL_SPEC)
    return gout(repo, "write-tree")


# ---------- processes ----------
def child_env():
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("CLAUDE_CODE_") or k in ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_PROJECT_DIR"):
            del env[k]
    return env


def pid_alive(pid):
    r = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"], capture_output=True)
    return ('"%d"' % pid) in r.stdout.decode("mbcs", "replace")


def kill_tree(proc):
    """Kill the process and its children. Returns True once it is confirmed gone."""
    pid = proc.pid
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True)
        for _ in range(20):
            if not pid_alive(pid):
                return True
            time.sleep(0.25)
        return False
    import signal
    try:
        os.killpg(pid, signal.SIGKILL)  # child runs in its own session / process group
    except OSError:
        pass
    try:
        proc.wait(timeout=5)
        return True
    except Exception:
        return False


def resolve_bin(cfg):
    b = shutil.which(cfg["copilot_bin"])
    if not b:
        raise RuntimeError("copilot executable not found: %s" % cfg["copilot_bin"])
    # On Windows the npm .cmd shim goes through cmd.exe, which can re-interpret parentheses, & etc.
    # in arguments. If npm-loader.js sits next to it, call it with node directly.
    if b.lower().endswith(".cmd"):
        d = os.path.dirname(b)
        loader = os.path.join(d, "node_modules", "@github", "copilot", "npm-loader.js")
        if os.path.isfile(loader):
            node = os.path.join(d, "node.exe")
            if not os.path.isfile(node):
                node = shutil.which("node") or "node"
            return [node, loader]
    return [b]


def run_proc(args, cwd, out_path, err_path, watch, timeout_s, idle_s):
    """Run a process under watch. Returns (status, exit_code, pid_gone)."""
    with open(out_path, "wb") as fo, open(err_path, "wb") as fe:
        p = subprocess.Popen(args, cwd=cwd, stdout=fo, stderr=fe, stdin=subprocess.DEVNULL, env=child_env(),
                             start_new_session=(os.name != "nt"))
        t0 = last = time.time()
        sig = None
        status = None
        while True:
            rc = p.poll()
            if rc is not None:
                break
            s = tuple(os.path.getsize(w) if os.path.exists(w) else -1 for w in watch)
            now = time.time()
            if s != sig:
                sig, last = s, now
            if now - t0 > timeout_s:
                status = "timeout"
            elif now - last > idle_s:
                status = "idle"
            if status:
                gone = kill_tree(p)
                try:
                    p.wait(timeout=5)
                except Exception:
                    pass
                return status, p.returncode, gone
            time.sleep(0.3)
    return ("ok" if rc == 0 else "nonzero_exit"), rc, True


SAFE_FLAGS = ["--disallow-temp-dir", "--disable-builtin-mcps", "--no-ask-user", "--sync-session=off",
              "--disable-client-telemetry", "--no-auto-update"]


# ---------- usage parsing ----------
def parse_usage(path):
    out = {"ai_credits": None, "input_tokens": None, "output_tokens": None, "total_tokens": None, "raw": None}
    if not os.path.exists(path):
        return out
    try:
        raw = jload(path)
    except Exception:
        return out
    out["raw"] = raw

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                yield k.lower(), v
                yield from walk(v)
        elif isinstance(o, list):
            for v in o:
                yield from walk(v)
    # Observed top-level fields (Copilot CLI 1.0.117): totalNanoAiu, totalPremiumRequestCost,
    # modelMetrics, lastCallInputTokens. Credits are ASSUMED to be totalNanoAiu / 1e9
    # (1 AI credit = 1e9 nano-AIU); compare against the CLI's /usage screen. Approximate.
    if isinstance(raw, dict) and isinstance(raw.get("totalNanoAiu"), (int, float)):
        out["nano_aiu"] = raw["totalNanoAiu"]
        out["ai_credits"] = raw["totalNanoAiu"] / 1e9
    for k, v in walk(raw):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        if k.startswith("lastcall"):
            continue  # value of the last call only, not a total
        if "credit" in k and out["ai_credits"] is None:
            out["ai_credits"] = v
        elif ("input" in k and "token" in k) or k in ("input", "prompt_tokens"):
            if out["input_tokens"] is None:
                out["input_tokens"] = v
        elif ("output" in k and "token" in k) or k in ("output", "completion_tokens"):
            if out["output_tokens"] is None:
                out["output_tokens"] = v
        elif k in ("total_tokens", "tokens", "total") and out["total_tokens"] is None:
            out["total_tokens"] = v
    return out


# ---------- check ----------
def cmd_check(a, cfg):
    model = a.model or cfg["model"]
    b = resolve_bin(cfg)
    r = subprocess.run(b + ["--version"], capture_output=True, timeout=60)
    print("version:", (r.stdout + r.stderr).decode("utf-8", "replace").strip())
    tmp = tempfile.mkdtemp(prefix="sandbox_coder_check_")
    try:
        usage = os.path.join(tmp, "usage.json")
        work = os.path.join(tmp, "empty")
        os.makedirs(work)
        args = b + ["-p", "Reply with exactly: SANDBOX_CODER_OK", "--model", model, "-s", "--max-ai-credits", "30",
                "--usage-output-file", usage, "--allow-all-tools", *SAFE_FLAGS, "-C", work]
        so, se = os.path.join(tmp, "o.txt"), os.path.join(tmp, "e.txt")
        status, rc, _ = run_proc(args, work, so, se, [so, se], CHECK_TIMEOUT_S, CHECK_TIMEOUT_S)

        def rd(p):
            return open(p, encoding="utf-8", errors="replace").read()
        o, e = rd(so), rd(se)
        if status == "ok" and "SANDBOX_CODER_OK" in o:
            print("PASS model=%s" % model)
            ok = True
        else:
            print("FAIL model=%s status=%s exit=%s" % (model, status, rc))
            print("--- stdout tail ---\n" + o[-3000:])
            print("--- stderr tail ---\n" + e[-3000:])
            print("hint: if the model ID is wrong, run `copilot` interactively and use /model to list the IDs your plan allows")
            ok = False
        if os.path.exists(usage):
            print("usage:", rd(usage).strip())
        return 0 if ok else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------- shared by run / resume ----------
def copilot_round(cfg, job, summ, rnd, prompt, resume):
    repo = os.path.join(job, "repo")
    sfx = "" if rnd == 1 else "_r%d" % rnd
    events = os.path.join(job, "events%s.jsonl" % sfx)
    errlog = os.path.join(job, "stderr%s.log" % sfx)
    usage = os.path.join(job, "usage%s.json" % sfx)
    share = os.path.join(job, "transcript%s.md" % sfx)
    src = summ["src"]
    args = resolve_bin(cfg) + ["-C", repo, "-p", prompt, "--model", summ["model"],
            "--reasoning-effort", summ["effort"], "--allow-all-tools",
            "--deny-tool", "shell(git push)", "--deny-tool", "shell(git commit)",
            "--deny-tool", "shell(git reset)", "--deny-tool", "shell(git checkout)",
            "--deny-tool", "write(%s/**)" % src.replace("\\", "/"),
            *SAFE_FLAGS, "--max-ai-credits", str(summ["max_credits"]),
            "--usage-output-file", usage, "--share", share, "--output-format", "json"]
    args += ["--resume", summ["session_id"]] if resume else ["--session-id", summ["session_id"]]
    t0 = time.time()
    try:
        status, rc, gone = run_proc(args, repo, events, errlog, [events, errlog, share],
                                    summ["timeout_min"] * 60, summ["idle_min"] * 60)
    except Exception as e:
        status, rc, gone = "error", None, True
        with open(errlog, "a", encoding="utf-8") as f:
            f.write("ERROR: %s\n" % e)
    dur = round(time.time() - t0, 1)
    if not gone:
        print("ALERT: could not confirm the process was killed")
    u = parse_usage(usage)
    # diff
    tree = stage_all(repo)
    base = summ["baseline"]
    patch = git(repo, "diff", "--cached", base, "--", ".", *EXCL_SPEC).stdout
    pname = "diff.patch" if rnd == 1 else "diff_r%d.patch" % rnd
    with open(os.path.join(job, pname), "wb") as f:
        f.write(patch)
    if rnd > 1:
        with open(os.path.join(job, "diff.patch"), "wb") as f:
            f.write(patch)
        prev = summ["rounds"][-1]["tree"]
        d = git(repo, "diff", prev, tree, "--", ".", *EXCL_SPEC).stdout
        with open(os.path.join(job, "diff_r%d_delta.patch" % rnd), "wb") as f:
            f.write(d)
    stat = gout(repo, "diff", "--cached", "--stat", base, "--", ".", *EXCL_SPEC)
    with open(os.path.join(job, "diffstat.txt"), "w", encoding="utf-8") as f:
        f.write(stat + "\n")
    ins = dele = nfiles = 0
    for line in gout(repo, "diff", "--cached", "--numstat", base, "--", ".", *EXCL_SPEC).splitlines():
        parts = line.split("\t")
        if len(parts) >= 3:
            nfiles += 1
            ins += int(parts[0]) if parts[0].isdigit() else 0
            dele += int(parts[1]) if parts[1].isdigit() else 0
    res = os.path.join(repo, "RESULT.md")
    if os.path.exists(res):
        shutil.copy2(res, os.path.join(job, "RESULT.md"))
        if rnd > 1:
            shutil.copy2(res, os.path.join(job, "RESULT_r%d.md" % rnd))
    # re-verify the original
    after = hash_tree(src, summ["exclude"])
    untouched = after == jload(os.path.join(job, "src_before.json"))
    if not untouched:
        print("ALERT: !!! the ORIGINAL src was modified (src_untouched=false) !!! %s" % src)
    rinfo = {"round": rnd, "status": status, "exit_code": rc, "duration_s": dur, "tree": tree,
             "ai_credits": u["ai_credits"], "input_tokens": u["input_tokens"],
             "output_tokens": u["output_tokens"], "usage_raw": u["raw"], "pid_gone": gone}
    summ["rounds"].append(rinfo)
    rs = summ["rounds"]
    has_cr = any(r.get("ai_credits") is not None for r in rs)
    summ.update(round=rnd, status=status, exit_code=rc,
                duration_s=round(sum(r["duration_s"] for r in rs), 1),
                ai_credits=sum((r.get("ai_credits") or 0) for r in rs) if has_cr else None,
                input_tokens=sum((r.get("input_tokens") or 0) for r in rs),
                output_tokens=sum((r.get("output_tokens") or 0) for r in rs),
                usage_raw=u["raw"], files_changed=nfiles, insertions=ins, deletions=dele,
                result_md_present=os.path.exists(res), src_untouched=untouched)
    jdump(os.path.join(job, "summary.json"), summ)
    print("[%s] round=%d status=%s exit=%s %ss credits=%s files=%d +%d -%d result_md=%s src_untouched=%s" % (
        summ["id"], rnd, status, rc, dur, summ["ai_credits"], nfiles, ins, dele,
        summ["result_md_present"], untouched))
    print("job dir:", job)
    return 0 if status == "ok" and untouched else 1


def slugify(s):
    s = re.sub(r"[^A-Za-z0-9_-]+", "-", s).strip("-")
    return (s or "job")[:40]


def cmd_run(a, cfg):
    src = os.path.abspath(a.src)
    task = os.path.abspath(a.task)
    if not os.path.isdir(src) or not os.path.isfile(task):
        print("src folder or task file not found")
        return 2
    pats = cfg["exclude"]
    total = sum(os.path.getsize(ab) for _, ab in walk_files(src, pats))
    if total > cfg["max_copy_mb"] * 1024 * 1024:
        print("REFUSE: src size %.1f MB > max_copy_mb %s" % (total / 1048576, cfg["max_copy_mb"]))
        return 2
    slug = slugify(a.name or os.path.splitext(os.path.basename(task))[0])
    base_id = datetime.now().strftime("%y%m%d_%H%M%S_") + slug
    jid, n = base_id, 1
    while os.path.exists(os.path.join(cfg["work_root"], jid)):
        n += 1
        jid = "%s-%d" % (base_id, n)
    job = os.path.join(cfg["work_root"], jid)
    repo = os.path.join(job, "repo")
    os.makedirs(repo)
    jdump(os.path.join(job, "src_before.json"), hash_tree(src, pats))
    copy_tree(src, repo, pats)
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "sandbox_coder")
    git(repo, "config", "user.email", "sandbox_coder@localhost")
    git(repo, "config", "core.autocrlf", "false")
    with open(os.path.join(repo, "AGENTS.md"), "w", encoding="utf-8") as f:
        f.write(AGENTS_MD)
    shutil.copy2(task, os.path.join(repo, "TASK.md"))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "baseline")
    base = gout(repo, "rev-parse", "HEAD")
    summ = {"id": jid, "task": task, "src": src, "model": a.model or cfg["model"],
            "effort": a.effort or cfg["effort"], "session_id": str(uuid.uuid4()), "round": 0,
            "timeout_min": a.timeout_min if a.timeout_min is not None else cfg["timeout_min"],
            "idle_min": a.idle_min if a.idle_min is not None else cfg["idle_min"],
            "max_credits": a.max_credits if a.max_credits is not None else cfg["max_credits"],
            "exclude": pats, "baseline": base,
            "rounds": [{"round": 0, "tree": gout(repo, "rev-parse", "HEAD^{tree}"), "duration_s": 0}]}
    prompt = "Read TASK.md and carry it out. Follow AGENTS.md. When done, write RESULT.md as AGENTS.md says."
    return copilot_round(cfg, job, summ, 1, prompt, False)


def find_job(cfg, jid):
    p = os.path.join(cfg["work_root"], jid)
    if not os.path.isdir(p):
        c = [d for d in os.listdir(cfg["work_root"]) if d.startswith(jid)] if os.path.isdir(cfg["work_root"]) else []
        if len(c) != 1:
            raise RuntimeError("job not found (or ambiguous): %s" % jid)
        p = os.path.join(cfg["work_root"], c[0])
    return p


def cmd_resume(a, cfg):
    job = find_job(cfg, a.job)
    summ = jload(os.path.join(job, "summary.json"))
    for k, v in (("timeout_min", a.timeout_min), ("idle_min", a.idle_min), ("max_credits", a.max_credits)):
        if v is not None:
            summ[k] = v
    rnd = summ["round"] + 1
    repo = os.path.join(job, "repo")
    name = "FOLLOWUP_%d.md" % rnd
    shutil.copy2(os.path.abspath(a.msg), os.path.join(repo, name))
    prompt = "Read %s and carry it out. Follow AGENTS.md. Update RESULT.md." % name
    return copilot_round(cfg, job, summ, rnd, prompt, True)


def cmd_list(a, cfg):
    root = cfg["work_root"]
    if not os.path.isdir(root):
        print("(no jobs) %s" % root)
        return 0
    for d in sorted(os.listdir(root)):
        sp = os.path.join(root, d, "summary.json")
        if os.path.exists(sp):
            s = jload(sp)
            print("%s  status=%s round=%s credits=%s files=%s +%s -%s src_untouched=%s" % (
                d, s.get("status"), s.get("round"), s.get("ai_credits"), s.get("files_changed"),
                s.get("insertions"), s.get("deletions"), s.get("src_untouched")))
        else:
            print("%s  (no summary)" % d)
    return 0


def main():
    ap = argparse.ArgumentParser(description="Delegate a coding task to GitHub Copilot CLI on a copy of your source folder")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="verify login and that the model is available")
    c.add_argument("--model")
    for nm in ("run", "resume"):
        r = sub.add_parser(nm)
        if nm == "run":
            r.add_argument("--task", required=True)
            r.add_argument("--src", required=True)
            r.add_argument("--name")
            r.add_argument("--model")
            r.add_argument("--effort")
        else:
            r.add_argument("--job", required=True)
            r.add_argument("--msg", required=True)
        r.add_argument("--timeout-min", type=float)
        r.add_argument("--idle-min", type=float)
        r.add_argument("--max-credits", type=float)
    sub.add_parser("list")
    a = ap.parse_args()
    cfg = load_config()
    if a.cmd in ("check", "run") and not (getattr(a, "model", None) or cfg["model"]):
        print("ERROR: no model set. Put a model ID in config.json (\"model\") or pass --model. "
              "Run `copilot` interactively and use /model to see the IDs your plan allows.")
        return 2
    try:
        return {"check": cmd_check, "run": cmd_run, "resume": cmd_resume, "list": cmd_list}[a.cmd](a, cfg)
    except RuntimeError as e:
        print("ERROR:", e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
