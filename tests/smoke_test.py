#!/usr/bin/env python3
"""kanban-stream smoke tests — stdlib only, no Hermes install required.

Run:  python3 tests/smoke_test.py
Exit: 0 = all checks passed, 1 = at least one failed.

These are distribution sanity checks, not a full test suite: they prove
the package is internally consistent (manifest vs code), compiles, has
no hardcoded machine paths, and that the pure helper functions behave.
The live behaviour (Telegram round-trip, hook wiring) is covered by
`hermes plugins doctor kanban-stream --ci` on a real install.
"""

import importlib.util
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INIT = os.path.join(ROOT, "__init__.py")
STEER = os.path.join(ROOT, "bin", "steer.py")
YAML = os.path.join(ROOT, "plugin.yaml")

failures = []
total_checks = 0


def check(name, ok, detail=""):
    global total_checks
    total_checks += 1
    print("%s %s%s" % ("PASS" if ok else "FAIL", name,
                       (" — " + detail) if detail and not ok else ""))
    if not ok:
        failures.append(name)

# 1. Both Python files compile.
for path in (INIT, STEER):
    try:
        compile(open(path).read(), path, "exec")
        check("compile %s" % os.path.relpath(path, ROOT), True)
    except SyntaxError as e:
        check("compile %s" % os.path.relpath(path, ROOT), False, str(e))

init_src = open(INIT).read()
yaml_src = open(YAML).read()

# 2. plugin.yaml hooks == hooks registered in code.
yaml_hooks = sorted(re.findall(r"^\s+-\s+(\w+)\s*$", yaml_src, re.M))
yaml_hooks = [h for h in yaml_hooks
              if h in ("pre_tool_call", "post_tool_call", "pre_llm_call",
                       "post_api_request", "kanban_task_completed",
                       "kanban_task_blocked")]
code_hooks = sorted(re.findall(r'register_hook\("(\w+)"', init_src))
check("manifest hooks match register() calls", yaml_hooks == code_hooks,
      "yaml=%s code=%s" % (yaml_hooks, code_hooks))

# 3. Required env vars are declared in the manifest.
for var in ("KANBAN_STREAM_BOT_TOKEN", "KANBAN_STREAM_ALLOWED_USERS"):
    check("requires_env declares %s" % var, var in yaml_src)

# 4. No hardcoded machine-specific absolute paths in the code.
for path in (INIT, STEER):
    src = open(path).read()
    bad = [m for m in re.findall(r"/home/\w+", src)]
    check("no hardcoded /home paths in %s" % os.path.relpath(path, ROOT),
          not bad, str(bad[:3]))

# 5. Version consistency: plugin.yaml vs module docstring.
yaml_ver = re.search(r'version:\s*"([\d.]+)"', yaml_src)
doc_ver = re.search(r"v(\d+\.\d+\.\d+)", init_src[:400])
check("version consistent (yaml vs docstring)",
      bool(yaml_ver and doc_ver and yaml_ver.group(1) == doc_ver.group(1)),
      "yaml=%s doc=%s" % (yaml_ver and yaml_ver.group(1),
                          doc_ver and doc_ver.group(1)))

# 6. Pure helpers behave (import the plugin module standalone — its
#    top-level imports are stdlib-only by design).
os.environ.setdefault("HERMES_KANBAN_TASK", "t_smoketest")
spec = importlib.util.spec_from_file_location("kanban_stream", INIT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

check("_is_error_result: error dict",
      mod._is_error_result({"error": "boom"}) is True)
check("_is_error_result: success dict mentioning errors is not an error",
      mod._is_error_result({"output": "0 errors found in log"}) is False)
check("_is_error_result: None is not an error",
      mod._is_error_result(None) is False)
check("_is_error_result: string result mentioning error is not an error",
      mod._is_error_result("Error: no JavaScript errors found") is False)
check("_is_error_result: traceback string is not an error",
      mod._is_error_result("Traceback (most recent call last): boom") is False)
check("_is_error_result: long log-tail string mentioning error is not an error",
      mod._is_error_result("error " * 500) is False)
check("_is_error_result: non-dict result (list) is not an error",
      mod._is_error_result(["error", "failed"]) is False)
check("_is_error_result: success=False dict is an error",
      mod._is_error_result({"success": False, "error": None}) is True)
check("_is_error_result: status 'failed' dict is an error",
      mod._is_error_result({"status": "failed", "output": "x"}) is True)
check("_arg_summary: command truncated to 80 chars",
      len(mod._arg_summary({"command": "x" * 200})) <= 91)
stream = mod._TaskStream("t_smoketest")
text = stream._format()
check("_format: renders task id and stays under Telegram limit",
      "t_smoketest" in text and len(text) <= 4000)
final = stream._format(final=True, summary="done")
check("_format: final frame shows total", "total" in final)

# 6b. Metric display (v1.0.3): total output tokens, never a tok/s rate —
# the old figure divided cumulative tokens by wall-clock elapsed and read
# as a generation rate. Zero tokens renders no suffix at all.
check("_format: zero tokens renders no token suffix",
      "out tok" not in text and "tok/s" not in text)
tok_stream = mod._TaskStream("t_smoketest")
tok_stream.add_completion_tokens(9412)
tok_text = tok_stream._format()
check("_format: tokens render as thousands-separated total",
      "9,412 out tok" in tok_text and "tok/s" not in tok_text)
tok_final = tok_stream._format(final=True, summary="done")
check("_format: final frame carries the out-tok total",
      "9,412 out tok" in tok_final and "tok/s" not in tok_final)

# D2: consecutive identical failure lines collapse to "<line> ×N".
# Offline harness: neutralise the Telegram send/edit path.
stream.schedule_edit = lambda force=False: None
err = "❌ terminal failed"
stream.push_error(err)
check("push_error: single failure pushes exactly one line",
      stream.tool_history == [err])
stream.push_error(err)
check("push_error: second identical failure collapses to ×2",
      stream.tool_history == ["%s ×2" % err]
      and stream.current_line == "%s ×2" % err)
stream.push_error(err)
check("push_error: 3 identical consecutive errors collapse to ×3",
      stream.tool_history == ["%s ×3" % err]
      and stream.current_line == "%s ×3" % err)
stream.push_error("❌ read_file failed")
check("push_error: a different failure line resets the run and appends",
      stream.tool_history == ["%s ×3" % err, "❌ read_file failed"]
      and stream.current_line == "❌ read_file failed")
stream.push_tool("🔍 terminal command='x'")
stream.push_error(err)
check("push_error: interleaved tool line breaks the consecutive run",
      stream.tool_history == ["%s ×3" % err, "❌ read_file failed",
                              "🔍 terminal command='x'", err])

# D3: a failed initial sendMessage must reset _send_in_flight —
# the latch wedged permanently on the first wire failure (429,
# timeout, reset), silencing the task's stream forever.
tg_calls = []
def _fake_tg_async(method, params, token, on_result=None):
    tg_calls.append((method, params, on_result))
mod._tg_async = _fake_tg_async
s2 = mod._TaskStream("t_smoketest_latch")
s2._token, s2._chat = "tok", "chat"
s2._creds = lambda resolve=True: (s2._token, s2._chat)
s2._do_send_initial()
check("latch: initial send armed, in-flight flag set",
      len(tg_calls) == 1 and s2._send_in_flight is True
      and tg_calls[0][0] == "sendMessage")
tg_calls[0][2](None)  # wire failure (telegram returned None)
check("latch: failed send resets the in-flight flag",
      s2._send_in_flight is False and s2.message_id is None)
s2._do_send_initial()
check("latch: retry is attempted after a failed send",
      len(tg_calls) == 2 and s2._send_in_flight is True)
tg_calls[1][2]({"ok": True, "result": {"message_id": 42}})
check("latch: success records the message id and clears the flag",
      s2.message_id == 42 and s2._send_in_flight is False)
s2._do_send_initial()
check("latch: no duplicate send once a message id exists",
      len(tg_calls) == 2)

# 7. steer.py --check exits 1 (not a crash) with no env configured.
env = {k: v for k, v in os.environ.items()
       if not k.startswith("KANBAN_STREAM_")}
proc = subprocess.run([sys.executable, STEER, "--check"],
                      capture_output=True, text=True, env=env, timeout=20)
check("steer.py --check fails clean without env",
      proc.returncode == 1 and "SELF-CHECK: FAILED" in proc.stdout,
      "rc=%s out=%s" % (proc.returncode, proc.stdout[-200:]))

print("\n%s (%d failure(s), %d/%d checks pass)" % (
    "SMOKE OK" if not failures else "SMOKE FAILED",
    len(failures), total_checks - len(failures), total_checks) if not failures else "SMOKE FAILED (%d failure(s))" % len(failures))
sys.exit(1 if failures else 0)
