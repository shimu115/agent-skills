#!/usr/bin/env python3
"""Run one naming recipe in a separate, restricted Python process.

The process is a damage-limiting layer, not a security sandbox.  The recipe
gets only the context JSON and must return a plan; all file operations are
performed by the parent process after review.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import sys
import traceback

sys.dont_write_bytecode = True


class _Discard:
    def write(self, _value):
        return 0

    def flush(self):
        return None


_BLOCKED_EVENTS = {
    "os.link",
    "os.symlink",
    "os.rename",
    "os.replace",
    "os.remove",
    "os.unlink",
    "os.rmdir",
    "os.mkdir",
    "os.makedirs",
    "os.chmod",
    "os.chown",
    "os.utime",
    "os.truncate",
    "os.startfile",
    "shutil.copyfile",
    "shutil.copymode",
    "shutil.copystat",
    "shutil.copytree",
    "shutil.move",
    "shutil.rmtree",
    "shutil.unpack_archive",
    "subprocess.Popen",
    "os.system",
    "os.exec",
    "os.spawn",
    "os.posix_spawn",
    "socket.__new__",
    "socket.connect",
    "socket.bind",
    "socket.getaddrinfo",
    "ctypes.dlopen",
    "ctypes.dlsym",
    "urllib.Request",
    "http.client.connect",
    "ftplib.connect",
    "smtplib.connect",
    "webbrowser.open",
    "sys.addaudithook",
}


def _audit(event, args):
    if event in _BLOCKED_EVENTS:
        raise PermissionError("recipe may not perform %s" % event)
    if event == "open":
        path = args[0] if args else None
        mode = args[1] if len(args) > 1 else None
        flags = args[2] if len(args) > 2 else None
        if isinstance(mode, str):
            if any(char in mode for char in "wax+"):
                raise PermissionError("recipe may not write files: %r" % (path,))
        elif isinstance(flags, int):
            write_flags = (
                os.O_WRONLY
                | os.O_RDWR
                | os.O_CREAT
                | os.O_TRUNC
                | os.O_APPEND
            )
            if flags & write_flags:
                raise PermissionError("recipe may not write files: %r" % (path,))


def _emit(payload):
    text = json.dumps(payload, ensure_ascii=True, allow_nan=False)
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def _error(message):
    _emit({"ok": False, "api_version": 1, "error": message})


def main(argv):
    if len(argv) != 3:
        _error("runner expects <recipe.py> <context.json>")
        return 2
    recipe_path = os.path.abspath(argv[1])
    context_path = os.path.abspath(argv[2])
    try:
        with open(context_path, "r", encoding="utf-8-sig") as handle:
            context = json.load(handle)
    except (OSError, ValueError) as exc:
        _error("cannot read recipe context: %s" % exc)
        return 1
    if not isinstance(context, dict):
        _error("recipe context must be a JSON object")
        return 1

    sys.addaudithook(_audit)
    try:
        spec = importlib.util.spec_from_file_location(
            "media_scraping_recipe", recipe_path
        )
        if spec is None or spec.loader is None:
            raise RuntimeError("cannot load recipe module")
        module = importlib.util.module_from_spec(spec)
        with contextlib.redirect_stdout(_Discard()):
            spec.loader.exec_module(module)
            api_version = getattr(module, "API_VERSION", None)
            if isinstance(api_version, bool) or api_version != 1:
                raise RuntimeError("recipe API_VERSION must be the integer 1")
            build_plan = getattr(module, "build_plan", None)
            if not callable(build_plan):
                raise RuntimeError("recipe must define build_plan(context)")
            plan = build_plan(context)
        if not isinstance(plan, dict):
            raise RuntimeError("build_plan() must return a JSON object")
        json.dumps(plan, ensure_ascii=True, allow_nan=False)
    except BaseException as exc:
        detail = traceback.format_exc(limit=20)
        if len(detail) > 8000:
            detail = detail[-8000:]
        _error("%s: %s\n%s" % (type(exc).__name__, exc, detail))
        return 1
    _emit({"ok": True, "api_version": 1, "plan": plan})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
