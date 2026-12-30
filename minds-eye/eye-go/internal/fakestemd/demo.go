package fakestemd

import (
	"strconv"
	"strings"
	"time"
)

// DemoHosts are the hosts of Demo's fleet, in the spike's order; the first is
// this machine and the others are its runners.
var DemoHosts = []string{"fabric", "maple", "laptop", "greenhouse"}

var demoOS = map[string]string{"maple": "darwin", "laptop": "linux", "greenhouse": "windows"}

type demoSession struct {
	host, name, project string
	pane                string // the pane class; served for local rows, and in the index for a stalled one
	state               string // the hook state
	age                 int64  // seconds since the last turn
	ctx                 int    // per cent of the context window; local rows only
	msg                 string
}

// The fleet of spike screens 1 and 6, and gb-branch-lead of screen 7's picker.
var demoSessions = []demoSession{
	{"fabric", "conductor", "conductor", "prompt-idle", "idle", 2, 41, ""},
	{"fabric", "brainstem", "galaxy-brain", "working", "working", 2, 63, ""},
	{"fabric", "daisy", "daisy", "prompt-idle", "idle", 120, 28, ""},
	{"fabric", "bosun", "bosun", "working", "working", 2, 55, ""},
	{"fabric", "kit-loop", "kit-loop", "prompt-idle", "idle", 3 * 3600, 12, ""},
	{"maple", "gb-lanes-lead", "gb-lanes-lead", "", "working", 2, 0, ""},
	{"maple", "demo-mesh", "demo-mesh", "stalled", "working", 14 * 60, 0, ""},
	{"maple", "gb-branch-lead", "gb-branch-lead", "", "working", 120, 0, ""},
	{"laptop", "eye-dev", "eye-dev", "", "working", 60, 0, ""},
	{"greenhouse", "demo-game", "demo-game", "", "idle", 6 * 60, 0, ""},
	{"greenhouse", "demo-docs", "demo-docs", "", "limit", 3600, 0, "limit→23Z"},
	{"greenhouse", "katra-n1", "katra-n1", "", "working", 2, 0, ""},
}

const (
	sgrBullet = "\x1b[36m⏺\x1b[0m "
	sgrOutput = "  \x1b[2m⎿\x1b[0m "
)

// demoBrainstem is the pane spike screens 1, 2, 5, 6 and 8 show, as one capture. Two of the
// spike's tool names are replaced (RO-17): board-feed by board-sync and stem-status by stem-report,
// because A10's word rule (tools/eye_grep_gate.py) forbids those words in non-test code.
var demoBrainstem = strings.Join([]string{
	sgrBullet + "Porting the board-sync lane-name fix (cdf345c) onto",
	"  port/pin-line-fixes-2026-12-22.",
	"",
	sgrBullet + "\x1b[1mBash\x1b[0m(python3 bin/stem-board-sync --selftest)",
	sgrOutput + "\x1b[32mselftest: 31 checks OK\x1b[0m",
	"",
	sgrBullet + "\x1b[1mEdit\x1b[0m(brainstem/bin/stem-board-sync)",
	sgrOutput + "Updated with 6 additions and 2 removals",
	"",
	sgrBullet + "Drop-and-count (7a57f48): porting the privacy-rule drop and its counter…",
	"  One question before the dropped line:",
	"  should the hourly cap be per runner or global?",
	"  \x1b[35m✻\x1b[0m \x1b[2mThinking… (12s · esc to interrupt)\x1b[0m",
	"\x1b[2m──────────────────────────────────────────────────────────────\x1b[0m",
	"\x1b[2m>\x1b[0m ",
}, "\n")

// demoConductor is the work side of spike screens 5 and 7.
var demoConductor = strings.Join([]string{
	sgrBullet + "brainstem is porting the pin-line fixes;",
	"  I'll route the grade to Daisy when gates",
	"  go green on fleet-node.",
	"",
	sgrBullet + "\x1b[1mBash\x1b[0m(stem-report --work)",
	sgrOutput + "6 lanes working · 1 wedged (demo-mesh)",
	"",
	sgrBullet + "demo-mesh has been wedged 14m. Restart it?",
	"",
	"\x1b[2m──────────────────────────────────────────────────\x1b[0m",
	"\x1b[36m›\x1b[0m yes, restart demo-mesh and tell me why",
}, "\n")

// Demo returns a fake holding the fleet, asks, sends and panes of the eye's
// design spike (spike/render.py and twoup.py), for --demo and tests. Three of
// the spike's lane names are replaced by demo-game, demo-mesh and demo-docs. It
// needs no fixture files. Times are relative to now.
func Demo() *Fake {
	f := empty(Options{})
	now := time.Now().Unix()

	agents, index, records := []Row{}, []Row{}, []Row{}
	remote := map[string][]Row{}
	for i, s := range demoSessions {
		ts := now - s.age
		local := s.host == DemoHosts[0]
		if local {
			id := strconv.Itoa(i + 1)
			created := now - 86400
			if s.name == "brainstem" {
				created = now - (3*3600 + 12*60)
			}
			row := Row{"id": "@" + id, "session": s.name, "window": "@" + id,
				"cc_state": s.state, "activity": ts, "pane": s.pane, "note": "", "why": "", "harness": "claude",
				"viewer": false, "seen_at": now, "pane_id": "%" + id, "pane_pid": 4000 + i,
				"created": created, "quiet_for": float64(s.age), "cc_role": "", "snoozed": nil,
				"last_turn": ts, "pinned": false, "clients": 0, "window_size": "latest",
				"mux": Row{"name": "tmux", "version": "3.4"},
				// ctx_tokens of a 200k window.
				"ctx_tokens": s.ctx * 2000, "ctx_limit": 200000}
			if s.name == "conductor" {
				row["cc_role"], row["pinned"] = "conductor", 1
			}
			agents = append(agents, row)
			f.SetDialog(s.name, Row{"session": s.name, "state": s.pane, "ask": "",
				"options": []string{}, "keys": []string{}})
		} else {
			remote[s.host] = append(remote[s.host], Row{"session": s.name, "runner": s.host, "live": true,
				"harness": "claude", "cwd": "demo/" + s.project, "kind": "pinned", "created": now - 86400,
				"brief": "", "state": s.state, "by": "hook", "ts": ts, "msg": s.msg, "last_msg": "",
				"recent": []any{}, "source": "gbd+bus"})
		}
		index = append(index, Row{"id": s.host + "/" + s.name, "name": s.name, "runner": s.host,
			"state": s.state, "live": "live", "ts": ts, "kind": "pinned", "project": s.project, "source": "bus",
			"observed": "", "harness": "claude", "pane": s.pane})
		records = append(records, Row{"host": s.host, "session": s.name, "shown": s.state, "since": ts,
			"project": s.project})

		key := s.name
		if !local {
			key += "@" + s.host
		}
		text := "\x1b[1m" + s.name + "\x1b[0m on " + s.host + "\n\x1b[36m❯\x1b[0m "
		switch s.name {
		case "brainstem":
			text = demoBrainstem
		case "conductor":
			text = demoConductor
		}
		f.SetScreen(key, text, 104, strings.Count(text, "\n")+1)
	}
	f.SetFleet(agents)

	runners := []Row{}
	for _, h := range DemoHosts[1:] {
		runners = append(runners, Row{"runner": h, "host": h, "os": demoOS[h], "reachable": true, "error": "",
			"bearer": "pin", "addr": h + ":7430", "sessions": remote[h]})
	}
	f.Set("/api/federation", Row{"at": now, "self": DemoHosts[0], "runners": runners})
	f.Set("/api/sessions-index", Row{"schema": "sessions-index/1", "at": now, "reconciled_at": now,
		"self": DemoHosts[0], "sessions": index, "snoozed": []string{}, "records": records})
	// RO-07 follows only stem-focus. Spike screen 2 is brainstem.
	f.Set("/api/focus", Row{"session": "brainstem", "ts": now - 60, "source": "stem-focus"})

	// Spike screen 3. An ask's project is its session, so each counts for that session only.
	iso := func(age int64) string { return time.Unix(now-age, 0).UTC().Format(time.RFC3339) }
	requests := []Row{
		{"id": "20261222-4b1e07", "kind": "choose", "store": "ask", "project": "demo-game",
			"text": "Ship the new lobby to the public build tonight?\n\n" +
				"Lobby redesign passed its gates (UX 9/9, e2e green on Windows\n" +
				"and macOS). The old lobby stays behind a flag for one week.",
			"opened": iso(360), "version": "v1",
			"options": []string{"Ship tonight (recommended by the lane)", "Hold until Monday", "Not yet: I'll write why"},
			"image":   "https://demo.invalid/lobby-v3.png",
			"by":      "demo-game", "session": "demo-game", "host": "greenhouse"},
		{"id": "20261222-7c2a19", "kind": "answer", "store": "ask", "project": "demo-game", "text": "timer default",
			"opened": iso(360), "version": "v1", "by": "demo-game", "session": "demo-game", "host": "greenhouse"},
		{"id": "20261222-9d30f4", "kind": "answer", "store": "ask", "project": "daisy", "text": "eye TUI choice",
			"opened": iso(120), "version": "v1", "by": "daisy", "session": "daisy", "host": "fabric"},
	}
	f.Set("/api/requests", Row{"generated": iso(0), "requests": requests})
	asks := []Row{}
	for i, q := range requests {
		opened := now - []int64{360, 360, 120}[i]
		asks = append(asks, Row{"id": q["id"], "project": q["project"], "text": q["text"], "state": "ask-opened",
			"opened": opened, "changed": opened, "src_offset": 0, "by": q["by"]})
	}
	f.Set("/api/asks", Row{"available": true, "at": now, "count": len(asks), "asks": asks})
	// The spike draws no board pins.
	f.Set("/api/board", Row{"available": true, "at": now, "count": 0, "board": []Row{}})
	f.Set("/api/decided", Row{"available": true, "at": now, "count": 2, "total": 2, "decided": []Row{
		{"type": "board-answer", "id": "9f4a8c", "text": "card 9f4a8c", "project": "bosun", "by": "bosun",
			"options": []string{"A", "B"}, "choice": 1, "label": "B", "asked_at": now - 7200, "decided_at": now - 3600},
		{"type": "ask-resolved", "id": "demo-sources", "text": "sources", "project": "kit-loop", "by": "kit-loop",
			"options": []string{"A", "B"}, "choice": 0, "label": "A", "asked_at": now - 14400, "decided_at": now - 10800}}})

	// Spike screen 4: the message still queued, and the three deliveries on the bus.
	const sent = "Port review: grade at the branch tip once gates are green on fleet-node; Bosun reads the security half."
	f.Set("/api/queue", Row{"queue": []Row{{"id": "2aecf7.62", "session": "bosun", "target": "bosun:0",
		"text": sent, "source": "eye", "waiting": 5.0, "tries": 1, "why": "pane busy, typed when free",
		"collapse": "", "harness": "claude", "stuck": false}}, "refused": []Row{}})
	f.Set("/api/bus", Row{"unconsumed": 0, "cursor": 1200, "size": 1200, "behind": 0, "watching": true,
		"watch_every": 30, "watch_age": 4.0, "silent_found": 0})
	for _, e := range []struct {
		age              int64
		name, state, msg string
	}{
		{254, "conductor", "sent", "mid 2aecf7.53"},
		{5, "brainstem", "sent", "mid 2aecf7.61 · typed"},
		{5, "bosun", "queued", "mid 2aecf7.62 · pane busy, typed when free"},
	} {
		f.PushBus(Row{"ts": now - e.age, "session": e.name, "window": "", "state": e.state, "msg": e.msg,
			"cwd": "", "ntype": "", "source": "eye", "last_msg": ""})
	}
	return f
}
