# Open questions

Unsettled things the plan depends on. Each gets an answer before the phase that needs it,
not before.

## Needed before the first proof

Items 1–3 have concrete proposals as of 2026-08-17: **`PROPOSALS-OQ1-3.md`**. They are
proposals, not answers — one of them (the transport, §1.1) asks the operator to reverse a decided
item, and all three are gated on their go. The questions stay open here until they answer.

Measured that day, read-only, and load-bearing for all three (detail in the proposals):
host-a is a **public** host at `203.0.113.10` with **no route back to the laptop**;
**no tailnet exists** on either machine; there is no `stockfish` and no `node` on PATH.

`claude` is installed there (2.1.220) **and working** — the operator confirmed, and a re-probe found two
live `claude` processes. An earlier line here said its "OAuth refresh token expired 2026-08-09"
and treated that as the first proof's blocker. **That inference was wrong and is withdrawn**
(PROPOSALS §2.1): the timestamp is real, but the credentials file had been rewritten with both
tokens empty while the CLI kept working, so the file is not an oracle for whether a machine can
run `claude`. Nothing is asked of the operator on that front.

1. **Runner claim protocol.** How does a runner claim a job without a central scheduler —
   bus append with compare-and-swap semantics? One claim file per job? The bus is
   append-only JSONL today; claiming needs exactly-once. Simplest honest option: the
   conductor assigns (placement-at-dispatch literally), runners never race. Costs: the
   conductor must be up to place. Acceptable for proof one?
2. **How does host-a get repo access + credentials?** Deploy keys per repo? A creds
   manifest per runner? Cartesia/YouTube tokens must not transit the bus.
3. **What is the bus across machines?** Per-machine `events.jsonl` federated by the
   conductor reading all of them (read federation), vs one shared bus. Read federation
   was the earlier lean — confirm it survives the job queue's needs (a requester on
   machine A must see results from machine B).

## Needed before sessions-as-requesters
4. **Authorization:** which sessions may post jobs, with what selectors, at what spend?
   A runaway session could queue unbounded work. Per-plan grant, like autonomy?
5. **Result addressing:** results "addressed to the requester" — delivered how? Bus event
   the requester's machine relays into its composer at idle (the guarded path), or a file
   the session reads?

## Needed before containerized orchard
6. **Image ownership:** who builds/updates the orchard image — the orchard session?
   Where does it registry? (Coolify box has a registry story already?)
7. **Artifact return:** renders are hundreds of MB. Bus carries pointers, but to what —
   shared storage? scp back? The Coolify box's /opt mounts?

## Genuinely open design tension
8. **Does the interactive session and its headless pipeline share state safely?**
   orchard session on the laptop + orchard jobs on host-a both writing build/
   artifacts and git state = the two-pipeline disease with extra steps. Likely answer:
   jobs work in worktrees and only the session merges — mirrors the fable-agent flow.
9. **Windows runner reality check.** claude CLI on Windows, tmux absent, path handling —
   the runner abstraction may need a Windows-native shape (no tmux, jobs only?).
   Willow's validation tasks are the concrete case; scope to what they need.
