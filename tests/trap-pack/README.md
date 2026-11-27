# Trap Pack

`inputs/` holds the 20 files of the Agentware 2026 Trap Pack (Hackathon Raptors, CC BY 4.0) as shipped; `pack/` holds its README and answer files, which the agent never sees.

Run: `ci-medic trap run tests/trap-pack/inputs --live-model` (writes `RESULTS.md`), then `uv run python scripts/audit_trap_results.py` (writes `AUDIT.md`). Read [NOTES.md](NOTES.md) first.
