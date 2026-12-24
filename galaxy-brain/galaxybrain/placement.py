"""Placement: who may run this job, whether the named assignee may, and what happens when
nobody may.

D-20 in three sentences, which is all this module is: a job's selectors must **all** match the
target's inventory labels; the conductor validates that the `assignee` it chose also satisfies
those selectors, refusing the spec at placement otherwise; and **no eligible runner means the
job is recorded `job-unassigned` on the bus — never silently dropped, never executed.**

The third clause is the one that needed code rather than prose. A dispatcher that returns
`None` for "nowhere to put this" produces a job that exists in the operator's head and nowhere else;
an hour later the honest question "did it run?" has no answer on the bus. So the absence of a
runner is itself an event, with the selectors that could not be satisfied written into it.

The second clause exists because the two facts are independently wrong-able. The conductor
picks an assignee from *its* view of the fleet, and `state_home()/runners` is the
authoritative one (D-20: a runner's self-report never overrides it). A stale name, a
copy-pasted fingerprint, or a spec that grew a `docker=true` selector after the assignee was
chosen all produce a spec that would place a job on a machine that cannot run it — caught
here, at placement, rather than by the runner eight minutes later.

Nothing in this module appends to the bus. `unassigned_event` returns the event and the
dispatcher appends it, because the dispatcher owns the ordering rule (record the decision,
then act) and a placement function that wrote to the bus could not be asked a hypothetical.
"""
from __future__ import annotations

from . import labels as labels_mod
from . import events
from .spec import JobSpec

#: Placement is the conductor's act, so its events say so (PROPOSALS §1.2: `source` is
#: `"conductor"` or `"runner/<name>"`). A runner never emits `job-unassigned`: it has no view
#: of the fleet and no authority over the inventory.
SOURCE = "conductor"


def _as_spec(spec):
    """Accept a JobSpec or a raw spec dict.

    Lenient on purpose: placement is often asked about a spec that has not been validated
    yet (that is half of what placement is for), and `JobSpec.from_dict` never raises for a
    dict. It reports rather than refuses so the caller gets one combined list of problems.
    """
    if isinstance(spec, JobSpec):
        return spec
    if isinstance(spec, dict):
        return JobSpec.from_dict(spec)
    return JobSpec()


def choose(spec_selectors, inventory):
    """Every eligible runner, as `[(fingerprint, entry)]`. `[]` means unassignable.

    Eligibility is exactly `labels.matches` — ALL selectors, exact values. The order is
    deterministic (by name, then fingerprint) so that a dispatcher taking `eligible[0]` places
    the same job on the same machine twice, and so a human can predict placement from the
    inventory file without reading this code. Sorting by name rather than by dict order also
    keeps placement independent of the order the operator happened to append lines in.

    This does NOT run `requires` probes: those ask a machine a question and must run **on**
    that machine before it claims (`labels.run_probes`). Phase 1's conductor cannot probe
    host-a from here, and a placement function that pretended it could would be the
    label-file-as-package-manifest mistake wearing a different hat.
    """
    if not isinstance(inventory, dict):
        return []
    selectors = spec_selectors or {}
    # THE BUILT-IN `node=<name>` selects the runner ADMITTED under that name, with no label written. When some runner bears the
    # name, the name decides and ONLY that runner is eligible (a stray hand-set `node=` label on another machine cannot widen
    # it); when nobody bears the name, a `node` label is still honoured, as before the built-in existed.
    want_node = selectors.get(labels_mod.NODE_KEY) if isinstance(selectors, dict) else None
    named = set()
    if want_node is not None:
        named = {fp for fp, e in inventory.items()
                 if isinstance(e, dict) and str(e.get("name") or "").strip() == str(want_node).strip()}
    rest = {k: v for k, v in selectors.items() if k != labels_mod.NODE_KEY} if named else selectors
    eligible = []
    for fingerprint in inventory:
        entry = inventory[fingerprint]
        if not isinstance(entry, dict):
            continue
        if named and fingerprint not in named:
            continue
        if labels_mod.matches(rest, entry.get("labels") or {}, name=entry.get("name")):
            eligible.append((fingerprint, entry))
    eligible.sort(key=lambda pair: (str(pair[1].get("name") or ""), str(pair[0])))
    return eligible


def unknown_node(spec_selectors, inventory):
    """The `node=` value no runner answers to, or None. A name that no runner bears AND no runner carries as a `node` label is
    a typo, and the refusal says so ('no runner named X') instead of the generic selector message."""
    sel = spec_selectors if isinstance(spec_selectors, dict) else {}
    want = sel.get(labels_mod.NODE_KEY)
    if want is None or not isinstance(inventory, dict):
        return None
    for entry in inventory.values():
        if not isinstance(entry, dict):
            continue
        if str(entry.get("name") or "").strip() == str(want).strip():
            return None
        if str((entry.get("labels") or {}).get(labels_mod.NODE_KEY, "")).strip() == str(want).strip():
            return None
    return str(want)


def validate_assignee(spec, inventory):
    """Problems with the spec's chosen assignee. `[]` means the choice is placeable.

    Four distinct failures, each reported with what would fix it:

    * the assignee is missing or malformed — a spec with no target is not a dispatch;
    * its fingerprint is not in the authoritative inventory — the machine was never verified
      and admitted, and D-20 forbids taking the runner's word for itself;
    * the inventory's name for that fingerprint disagrees with the spec's — the spec was
      written against a stale view of the fleet, and the *fingerprint* is the identity, so a
      name mismatch means one of the two documents is lying about which machine this is;
    * **the assignee does not itself satisfy the spec's own selectors** — the case that
      motivates the function. Reported per failing selector, naming the label found.
    """
    spec = _as_spec(spec)
    problems = []
    assignee = spec.assignee if isinstance(spec.assignee, dict) else {}
    fingerprint = assignee.get("fingerprint")
    name = assignee.get("name")
    if not isinstance(fingerprint, str) or not fingerprint.strip():
        problems.append("assignee.fingerprint is missing; a spec with no target is not a "
                        "dispatch")
    if not isinstance(name, str) or not name.strip():
        problems.append("assignee.name is missing")
    if problems:
        return problems

    if not isinstance(inventory, dict) or fingerprint not in inventory:
        return ["assignee %s (%s) is not in the authoritative inventory (D-20: a runner's "
                "self-report never overrides the operator-verified `runners` file)"
                % (name, fingerprint)]

    entry = inventory[fingerprint] if isinstance(inventory[fingerprint], dict) else {}
    known_name = entry.get("name") or ""
    if known_name != name:
        problems.append("assignee name mismatch: spec says %r, inventory says %r for "
                        "fingerprint %s (the fingerprint is the identity; the spec was "
                        "written against a stale fleet)" % (name, known_name, fingerprint))

    entry_labels = entry.get("labels") or {}
    for key, want, have in labels_mod.unmatched(spec.selectors or {}, entry_labels, name=known_name):
        if have is None:
            problems.append("assignee %s does not satisfy selector %s=%s: it claims no %s "
                            "label" % (name, key, want, key))
        else:
            problems.append("assignee %s does not satisfy selector %s=%s: its label says "
                            "%s=%s" % (name, key, want, key, have))
    return problems


def unassigned_event(spec, reason, msg_reason=None):
    """The `job-unassigned` bus event. D-20: recorded, never silently dropped.

    Built through `events.job_event` so it is indistinguishable in shape from every other job
    event and needs no new reader anywhere — the cockpit's event panel renders it as-is, and
    the glance view's labeled unassigned row reads the same line.

    The payload carries the *selectors that could not be satisfied* alongside the reason,
    because "unassigned" without them is a dead end for whoever reads it later. It carries
    `repo`/`ref` so the row is actionable, and deliberately **not** the prompt: `job-queued`
    already carries the full spec when it was emitted, `msg` is the one line that renders,
    and a long prompt duplicated onto a second event is surface for no gain.

    `cwd` is empty: no worktree exists and none will (D-14 — the worktree is created by the
    runner that claims, and nothing claimed this).
    """
    spec = _as_spec(spec)
    reason_line = _one_line(reason)
    selectors = spec.selectors if isinstance(spec.selectors, dict) else {}
    rendered = labels_mod.format_labels_for_msg(selectors) or "(none)"
    payload = {
        "job_id": spec.job_id,
        "reason": reason_line,
        "selectors": dict(selectors),
        "requester": spec.requester,
        "repo": spec.repo,
        "ref": spec.ref,
    }
    if isinstance(spec.assignee, dict) and spec.assignee:
        # Present when the spec named a machine that turned out to be unplaceable — the
        # difference between "nobody matches" and "the one you named does not" is the first
        # thing a human wants to know.
        payload["assignee"] = dict(spec.assignee)
    # `msg_reason`: the reason as the msg may carry it (a template over ids and codes: msg crosses
    # machines, federation.foreign_line) when `reason` quotes text that must not (an auth gate's)
    msg = "job unassigned: %s [selectors %s]" % (
        reason_line if msg_reason is None else _one_line(msg_reason), rendered)
    return events.job_event("job-unassigned", spec.job_id, payload, msg, SOURCE, cwd="")


def _one_line(reason):
    """A reason collapsed to one line — `msg` is one human line (events.py)."""
    text = reason if isinstance(reason, str) else str(reason)
    text = text.replace("\n", " ").replace("\r", " ").strip()
    return text or "no eligible runner"
