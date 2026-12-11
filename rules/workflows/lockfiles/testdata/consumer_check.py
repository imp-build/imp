"""Check Luau lockfile generation with the host download and hash tools.

The default check locks a local artifact through a selectorless goal. A
second local check writes a lockfile that is larger than the Windows
command-line limit (32767 characters) and the Linux argument limit (128 KiB).
With --real-lockfile, the check also regenerates the shipped luau-analyze
lockfile from its real downloads and compares the bytes.
"""

import argparse
import filecmp
import functools
import hashlib
import http.server
import json
import os
import subprocess
import tempfile
import threading
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[4]
SHIPPED_ANALYZER_LOCK = REPOSITORY / "rules/imp/luau/luau-analyze.lock"
ANALYZER_WORKSPACE = """require("@imp/rules/workflows/lockfiles")
local luau = require("@imp/rules/imp/luau")
return {
    analyzer = luau.luau_analyzer_toolchain("0.709", { lockfile = "@workspace/luau-analyze.lock" }),
}
"""


def assert_workspace_files(root, expected):
    """Actions write only into their sandboxes, not into the workspace."""
    found = sorted(path.name for path in root.iterdir())
    assert found == sorted(expected), found


# The Windows command-line limit, in characters, and the Linux limit of one
# argument (MAX_ARG_STRLEN), in bytes.
WINDOWS_COMMAND_LINE_LIMIT = 32767
LINUX_ARGUMENT_LIMIT = 128 * 1024

# The large lockfile has LARGE_VERSIONS versions. Each URL has a query of
# LARGE_URL_PADDING characters, which the local server ignores. Long URLs make
# a large lockfile from few download actions, and each URL stays shorter than
# the command-line limit.
LARGE_VERSIONS = 40
LARGE_URL_PADDING = 4000


def check_local_lockfile(binary, env, versions=("2.0.0",), url_padding=0):
    """Lock `versions` of a local artifact, and check the bytes of the file.

    Each version has the URL of the artifact with a query of `url_padding`
    characters. The check returns the size of the lockfile in bytes.
    """
    with tempfile.TemporaryDirectory(prefix="imp-lockfiles-consumer-") as directory:
        root = Path(directory)
        artifact = b"local lockfile consumer artifact\n"
        (root / "artifact").write_bytes(artifact)
        handler = functools.partial(
            http.server.SimpleHTTPRequestHandler, directory=root
        )
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/artifact"
            if url_padding:
                url += "?pad=" + "x" * url_padding
            (root / "imp.workspace.luau").write_text(
                """local core = require("@imp/core")
local lockfiles = require("@imp/rules/workflows/lockfiles")
local spec = {
    name = "local", versions = VERSIONS,
    lockfile = "@workspace/local.lock",
    platforms = { { os = "linux", arch = "x86_64" } },
    download_url = function() return URL end,
    artifact_name = function() return "artifact" end,
}
lockfiles.register_builtin_lockfile(spec)
core.goal("local-lockfiles", lockfiles.graph_gen_lockfiles_goal, {
    selection = "none",
    roots = function()
        local roots = {}
        for _, item in ipairs(lockfiles.builtin_lockfiles()) do
            table.insert(roots, { address = item.lockfile, root = lockfiles.generate_builtin_lockfile(item) })
        end
        return roots
    end,
})
return {}
""".replace("URL", json.dumps(url)).replace(
                    "VERSIONS",
                    "{ " + ", ".join(json.dumps(version) for version in versions) + " }",
                ), encoding="utf-8"
            )
            destination = root / "local.lock"
            destination.write_text('{"tool":"local","versions":{"stale":{}}}\n', encoding="utf-8")

            def run(success):
                result = subprocess.run(
                    [str(binary), "goal", "local-lockfiles"],
                    cwd=root,
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=120,
                    check=False,
                    encoding="utf-8",
                )
                print(result.stdout + result.stderr)
                assert (result.returncode == 0) == success, result.returncode

            workspace_files = ["imp.workspace.luau", "local.lock", "artifact"]
            run(True)
            before = destination.read_bytes()
            entry = {
                "url": url,
                "artifact": "artifact",
                "size": len(artifact),
                "sha256": hashlib.sha256(artifact).hexdigest(),
            }
            # The lockfile has its versions in sorted order.
            expected = {
                "tool": "local",
                "versions": {
                    version: {"linux/x86_64": entry} for version in sorted(versions)
                },
            }
            assert before == (json.dumps(expected, indent=2) + "\n").encode(), before
            assert_workspace_files(root, workspace_files)
            run(True)
            assert destination.read_bytes() == before
            (root / "artifact").unlink()
            run(False)
            # A failed goal does not publish, so the workspace file stays.
            assert destination.read_bytes() == before
            assert_workspace_files(root, workspace_files[:2])
            print(f"Lockfile consumer check passed: {len(before)} bytes")
            return len(before)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


def check_real_lockfile(binary, env):
    with tempfile.TemporaryDirectory(prefix="imp-lockfiles-real-") as directory:
        root = Path(directory)
        (root / "imp.workspace.luau").write_text(ANALYZER_WORKSPACE, encoding="utf-8")
        result = subprocess.run(
            [str(binary), "gen-lockfiles", "//:analyzer"],
            cwd=root,
            env=env,
            text=True,
            capture_output=True,
            timeout=600,
            check=False,
            encoding="utf-8",
        )
        print(result.stdout + result.stderr)
        assert result.returncode == 0, result.returncode
        assert_workspace_files(root, ["imp.workspace.luau", "luau-analyze.lock"])
        assert filecmp.cmp(
            root / "luau-analyze.lock", SHIPPED_ANALYZER_LOCK, shallow=False
        ), "the regenerated luau-analyze lockfile differs from the shipped lockfile"
        print("Real lockfile check passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--imp", type=Path, required=True)
    parser.add_argument(
        "--real-lockfile",
        action="store_true",
        help="also regenerate the shipped luau-analyze lockfile from its downloads",
    )
    args = parser.parse_args()
    binary = args.imp.resolve()
    env = os.environ.copy()
    check_local_lockfile(binary, env)
    size = check_local_lockfile(
        binary,
        env,
        versions=[f"1.0.{index:02}" for index in range(LARGE_VERSIONS)],
        url_padding=LARGE_URL_PADDING,
    )
    assert size > max(WINDOWS_COMMAND_LINE_LIMIT, LINUX_ARGUMENT_LIMIT), size
    if args.real_lockfile:
        check_real_lockfile(binary, env)


if __name__ == "__main__":
    main()
