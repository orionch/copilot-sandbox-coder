# copilot-sandbox-coder

Hand a coding task from a Claude Code session (or any script) to **GitHub Copilot CLI**, let it work on a **copy** of your source folder, and get the result back as a diff. Standard library only, one Python file.

## Why
- A cheap second coder for Claude Code: the main session writes a task file, Copilot (any model your plan offers) does the typing, the main session reviews.
- Isolation: Copilot only ever sees and edits a copy. The original is re-hashed after every run; if anything changed you get `ALERT` and exit code 1.
- You review the diff yourself. There is deliberately no "apply" command.

## Requirements
- Python 3.9+, git on PATH
- Node.js and the Copilot CLI: `npm i -g @github/copilot`
- A GitHub Copilot plan that includes the model you want; authenticated via `gh auth login` or `copilot login`

Developed and tested mainly on Windows (taskkill, npm `.cmd` shim handling). A POSIX path exists (process-group kill, `fake_copilot.sh`) but has not been run by the author; see Caveats.

## Usage
```
python sandbox_coder.py check [--model ID]     # once: verify login + model
python sandbox_coder.py run --task TASK.md --src <folder> [--name slug] [--model ID] [--effort low|medium|high]
                            [--timeout-min N] [--idle-min N] [--max-credits N]
python sandbox_coder.py resume --job <id> --msg followup.md   # same Copilot session, round 2, 3, ...
python sandbox_coder.py list
```
Time options accept decimals (0.5 = 30 s). Job data lives in `<work_root>/<id>/`.

## Outputs (per job)
- `diff.patch` (cumulative), `diff_r<n>_delta.patch` (that round only), `diffstat.txt`
- `RESULT.md` (what Copilot says it did - re-run the tests yourself, do not trust it)
- `summary.json` (status, exit code, duration, credits, tokens, `src_untouched`, per-round data), plus raw `events.jsonl`, `stderr.log`, `usage.json`, `transcript.md`

## Safety model
- Work happens in `<job>/repo`, a fresh git repo containing the copy (minus `exclude` patterns) plus `AGENTS.md` and `TASK.md`.
- The copy gets deny rules: `--deny-tool` for `git push/commit/reset/checkout` and for writes to the original path; `AGENTS.md` tells the agent to stay inside the folder, not install or use the network, and be honest about tests. These are guardrails for a cooperative agent, not an OS sandbox: `--allow-all-tools` is used inside the copy.
- Timeout and idle (no output growth) watchdogs kill the whole process tree.
- The original is hashed before and after; any difference sets `src_untouched=false`, prints `ALERT`, exit code 1.
- Refuses sources larger than `max_copy_mb`.

## Configuration
`config.json` next to the script (copy `config.example.json`; optional - defaults apply without it):

| key | default | meaning |
|---|---|---|
| `copilot_bin` | `copilot` | Copilot CLI executable |
| `model` | *(empty — required)* | any model ID your Copilot plan offers; `check`/`run` refuse to start without one. If `check` fails, start `copilot` interactively and use `/model` to see the IDs your plan allows |
| `effort` | `high` | reasoning effort |
| `timeout_min` / `idle_min` | 40 / 10 | wall-clock and no-output limits per round |
| `max_credits` | 300 | passed as `--max-ai-credits` (the CLI requires at least 30) |
| `work_root` | `<tmp>/claude-scratch/sandbox_coder` | where jobs are created |
| `max_copy_mb` | 200 | size limit of the copied source |
| `exclude` | `.git`, `node_modules`, ... | fnmatch patterns left out of the copy and the hash |

Environment overrides: `SANDBOX_CODER_COPILOT_BIN`, `SANDBOX_CODER_WORK_ROOT`.

## Snippet for CLAUDE.md
```
## Delegating coding to Copilot
For well-specified coding tasks, write a self-contained TASK.md (goal, files, how to test, what not to touch), then run:
  python /path/to/sandbox_coder.py run --task TASK.md --src <project folder> --name <slug>
Read <job>/diffstat.txt and diff.patch, re-run the tests yourself, then apply the patch to the real files yourself.
For corrections use `resume --job <id> --msg followup.md`. If the output shows ALERT or src_untouched=false, stop and report.
```

## Tests
`python -X utf8 tests/run_tests.py` - uses a fake copilot (`tests/fake_copilot.py`); no real calls, no credits. Tests are run on Windows; the POSIX path (`fake_copilot.sh`, process-group kill) is untested.

## Caveats
- The content of the copy is sent to GitHub Copilot. Put only what the task needs into `--src`.
- Credits parsing is approximate. It has been exercised only against the fake copilot in the tests and against field notes from one real `check` call (Copilot CLI 1.0.117, account without a plan): the usage JSON (`--usage-output-file`) had top-level `totalNanoAiu`, `totalPremiumRequestCost`, `totalUserRequests`, `totalApiDurationMs`, `codeChanges`, `modelMetrics`, `lastCallInputTokens`/`lastCallOutputTokens`. `ai_credits = totalNanoAiu / 1e9` is an assumption; compare with the CLI's `/usage`. Token totals depend on the `modelMetrics` shape and may be missing.
- A full real coding run with a paid plan has not been verified by the author; Copilot CLI flags may change between versions.
- This is a guardrail, not an escape-proof sandbox; see Safety model.

## 한국어 요약
Claude Code 같은 메인 세션이 코딩 작업을 GitHub Copilot CLI에 맡기는 도구입니다. 원본 폴더는 건드리지 않고 사본에서만 작업시키며, 결과는 diff.patch / RESULT.md / summary.json 으로 돌려받습니다. 적용(apply)은 직접 검토한 뒤 사람이 합니다. 실행 후 원본을 다시 해시해 바뀌었으면 ALERT 와 종료코드 1을 냅니다. 모델은 `config.json` 의 `model` 로 자유롭게 지정하고, `check` 가 실패하면 대화형 `copilot` 의 `/model` 에서 쓸 수 있는 모델 ID 를 확인하세요. 사본 내용은 GitHub Copilot 으로 전송되며, 크레딧 계산은 근사치입니다. 주로 Windows 에서 개발·검증했습니다.
