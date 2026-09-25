---
description: Phase 0 health checks plus a live Resolve bridge ping
---
1. Run `python tools/doctor.py --gpu`. Show one table: component | found | status | fix.
2. Ping the MCP, read-only:
   - `mcp__davinci-resolve__resolve_control` action `get_version`. Expect 21.0.4.x; the edition is in `~/.config/davinci-resolve-mcp/host-model-probe.json`.
   - `mcp__davinci-resolve__project_manager` action `get_current`.
3. If the ping fails, walk the troubleshooting list in CLAUDE.md **once** and name the item that applies. Don't loop.
4. Never install or update anything. Give the fix commands for the user to approve.
