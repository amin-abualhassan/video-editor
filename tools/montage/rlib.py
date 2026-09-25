"""In-process Resolve driver: imports the MCP server module and calls its tool functions
directly, over the same in-app bridge (DAVINCI_RESOLVE_BRIDGE=1). Import only from a
script that called mcommon.ensure_mcp_venv().

    from rlib import R
    R.call("timeline", "get_current")
    R.use_timeline("job — montage v1")      # set_current by name + confirm
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from mcommon import MCP_ROOT

sys.path.insert(0, str(MCP_ROOT))


class ResolveError(RuntimeError):
    def __init__(self, tool, action, err):
        self.tool, self.action, self.err = tool, action, err
        msg = err.get("message") if isinstance(err, dict) else str(err)
        super().__init__(f"{tool}.{action}: {msg}")


class _R:
    def __init__(self):
        self._S = None
        self.log: list[dict] = []

    @property
    def S(self):
        if self._S is None:
            import logging
            logging.disable(logging.WARNING)
            import src.server as server  # noqa: E402
            self._S = server
        return self._S

    def call(self, tool: str, action: str, params: dict | None = None, ok_false: bool = False, confirm: bool = False):
        """confirm=True: if the MCP answers CONFIRMATION_REQUIRED (destructive-op guard), re-call once with its
        confirm_token. Use only on objects this run created itself."""
        fn = getattr(self.S, tool)
        t0 = time.time()
        out = fn(action, params or {})
        if confirm:
            res0 = out.get("result", out) if isinstance(out, dict) else out
            if isinstance(res0, dict) and res0.get("status") == "confirmation_required" and res0.get("confirm_token"):
                out = fn(action, {**(params or {}), "confirm_token": res0["confirm_token"]})
        if hasattr(out, "__await__"):
            import asyncio
            out = asyncio.run(out)
        res = out.get("result", out) if isinstance(out, dict) else out
        entry = {"tool": tool, "action": action, "params": _brief(params), "ms": int((time.time() - t0) * 1000)}
        err = res.get("error") if isinstance(res, dict) else None
        if err:
            entry["error"] = err if isinstance(err, str) else err.get("message")
            self.log.append(entry)
            raise ResolveError(tool, action, err)
        if isinstance(res, dict):
            res.pop("_operation", None)
            if res.get("success") is False and not ok_false:
                entry["error"] = "success:false"
                self.log.append(entry)
                raise ResolveError(tool, action, {"message": f"success=false {json.dumps(res)[:400]}"})
        self.log.append(entry)
        return res

    def try_call(self, tool, action, params=None):
        try:
            return True, self.call(tool, action, params)
        except Exception as e:  # noqa: BLE001
            return False, str(e)

    def use_timeline(self, name: str) -> dict:
        """Make `name` current and confirm by name. Returns get_current()."""
        self.call("timeline", "set_current", {"name": name})
        cur = self.call("timeline", "get_current")
        if cur.get("name") != name:
            raise ResolveError("timeline", "set_current", {"message": f"current is {cur.get('name')!r}, wanted {name!r}"})
        return cur

    def save_log(self, path: Path) -> None:
        path.write_text(json.dumps(self.log, indent=1, ensure_ascii=False, default=str), encoding="utf-8")


def _brief(p):
    s = json.dumps(p, default=str) if p else ""
    return s if len(s) < 300 else s[:300] + "..."


R = _R()
