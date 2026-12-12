# Deployment log

| Date | What I tried | What happened | What I changed |
|---|---|---|---|
| 2026-12 | Simulator built on pymodbus's server | pymodbus 3.16 had moved its datastore to a new API; server crashed on start | Wrote a minimal Modbus TCP server; kept pymodbus for the client only |
| 2026-12 | Full agent flow against the simulator over TCP | Agent's 0 → 40% speed request refused by the step limit; staged to 20%, approved, verified; pump start approved and verified | Rejection messages now tell the agent how to proceed ("change it in smaller steps") |
