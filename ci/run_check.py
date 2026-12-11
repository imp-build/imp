#!/usr/bin/env python3
"""Run one CI check and keep its command, exit code, and output as evidence.

Usage: ci/run_check.py [--timeout <seconds>] <name> -- <command> [<argument>...]
       ci/run_check.py --exclude <name> <task>
       ci/run_check.py --gate

The output goes to the step log and to ci-evidence/<name>.log. The script
appends one row to ci-evidence/summary.tsv and exits with the exit code of the
command. A command that cannot start gets exit code 127. A command that runs
longer than the timeout (default 2700 seconds) is stopped, with its child
processes, and gets exit code 124. Thus one check that does not stop cannot
use all the time of the job and remove the evidence of the later checks.

--exclude records a check that the job does not run, and the task that owns
it. --gate prints the summary and fails if a check has a non-zero exit code.
The job runs each check even when an earlier check fails, and runs the gate
last. A workflow uploads ci-evidence/ as an artifact.
"""

import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

EVIDENCE = Path("ci-evidence")
SUMMARY = EVIDENCE / "summary.tsv"
EXCLUDED = "excluded"
TIMEOUT = 2700
TIMED_OUT = 124
# After the command exits or times out, the seconds to wait for the rest of
# the output.
OUTPUT_GRACE = 5


def append_row(name, exit_code, seconds, command):
    EVIDENCE.mkdir(exist_ok=True)
    if not SUMMARY.exists():
        SUMMARY.write_text("name\texit\tseconds\tcommand\n", encoding="utf-8")
    with open(SUMMARY, "a", encoding="utf-8") as rows:
        rows.write(f"{name}\t{exit_code}\t{seconds}\t{command}\n")


def gate():
    if not SUMMARY.exists():
        sys.exit(f"{SUMMARY} does not exist")
    rows = SUMMARY.read_text(encoding="utf-8").splitlines()
    print("\n".join(rows))
    failed = [
        row.split("\t")[0]
        for row in rows[1:]
        if row.split("\t")[1] not in ("0", EXCLUDED)
    ]
    if failed:
        sys.exit(f"failed checks: {', '.join(failed)}")


def stop_tree(process):
    """Stop `process` and its child processes. A child that keeps the output
    pipe open would otherwise keep the output loop open."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(process.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            # The process group stopped after the timeout. There is nothing to stop.
            pass


def run(name, command, timeout):
    EVIDENCE.mkdir(exist_ok=True)
    started = time.monotonic()
    with open(EVIDENCE / f"{name}.log", "wb") as log:
        log.write(f"$ {shlex.join(command)}\n".encode())
        log.flush()
        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                # The log keeps the output bytes. Python checks print UTF-8, so
                # that the log has one encoding on each platform.
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                start_new_session=os.name != "nt",
            )
        except OSError as error:
            message = f"cannot start command: {error}\n"
            sys.stdout.write(message)
            log.write(message.encode())
            code = 127
        else:
            assert process.stdout is not None
            output = process.stdout

            def copy_output():
                for chunk in output:
                    sys.stdout.buffer.write(chunk)
                    sys.stdout.buffer.flush()
                    log.write(chunk)

            # A thread copies the output, so that a timeout does not wait
            # for the pipe. A detached child (an MSYS background process on
            # Windows) can keep the pipe open after the stop.
            reader = threading.Thread(target=copy_output, daemon=True)
            reader.start()
            try:
                code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                stop_tree(process)
                process.wait()
                reader.join(OUTPUT_GRACE)
                message = f"stopped after the timeout of {timeout} seconds\n"
                sys.stdout.write(message)
                log.write(message.encode())
                code = TIMED_OUT
            else:
                # A child process of the command can keep the pipe open
                # after the command exits.
                reader.join(OUTPUT_GRACE)
                if reader.is_alive():
                    message = "the output pipe is open after the command exited\n"
                    sys.stdout.write(message)
                    log.write(message.encode())
        log.write(f"exit: {code}\n".encode())
    seconds = time.monotonic() - started
    append_row(name, code, f"{seconds:.1f}", shlex.join(command))
    print(f"{name}: exit {code} in {seconds:.1f}s")
    sys.exit(code)


def main():
    arguments = sys.argv[1:]
    timeout = TIMEOUT
    if len(arguments) >= 2 and arguments[0] == "--timeout":
        timeout = int(arguments[1])
        arguments = arguments[2:]
    if arguments == ["--gate"]:
        gate()
    elif len(arguments) == 3 and arguments[0] == "--exclude":
        append_row(arguments[1], EXCLUDED, "0.0", arguments[2])
    elif len(arguments) >= 3 and arguments[1] == "--":
        run(arguments[0], arguments[2:], timeout)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
