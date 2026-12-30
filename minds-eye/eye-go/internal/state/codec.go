package state

import (
	"encoding/json"
	"fmt"
	"maps"
	"slices"
	"strconv"
	"time"
)

// object is a JSON object with its members not yet decoded. Decoding member by
// member is what lets one bad field cost only itself, and lets unknown keys be
// written back.
type object = map[string]json.RawMessage

type decoder struct{ problems []string }

func (d *decoder) bad(field string) {
	d.problems = append(d.problems, "state.json: bad "+field+": ignored")
}

// get decodes o[key] into a T. An absent or null member is silently missing; a
// wrong type is a problem.
func get[T any](d *decoder, o object, key, field string) (T, bool) {
	var v T
	raw, ok := o[key]
	if !ok || string(raw) == "null" {
		return v, false
	}
	if json.Unmarshal(raw, &v) != nil {
		d.bad(field)
		var zero T
		return zero, false
	}
	return v, true
}

func (d *decoder) state(doc object) State {
	s := Default()
	if o, ok := get[object](d, doc, "twoup", "twoup"); ok {
		d.twoup(o, &s.TwoUp)
	}
	if o, ok := get[object](d, doc, "hosts", "hosts"); ok {
		s.Hosts.Favourites = d.strings(o, "favourites", "hosts.favourites", maxName)
	}
	if o, ok := get[object](d, doc, "keys", "keys"); ok {
		if v, ok := get[string](d, o, "leader", "keys.leader"); ok && v != "" {
			if clean(v, maxName) {
				s.Keys.Leader = v
			} else {
				d.bad("keys.leader")
			}
		}
	}
	if list, ok := get[[]json.RawMessage](d, doc, "slots", "slots"); ok {
		seen := map[int]bool{}
		for i, raw := range list {
			slot, ok := decodeSlot(raw)
			if !ok || seen[slot.ID] {
				d.bad(fmt.Sprintf("slots[%d]", i))
				continue
			}
			seen[slot.ID] = true
			s.Slots = append(s.Slots, slot)
		}
	}
	s.HelpSeen, _ = get[bool](d, doc, "help_seen", "help_seen")
	for _, line := range d.strings(doc, "history", "history", maxCommand) {
		s.AddHistory(line)
	}
	return s
}

// strings decodes a list of strings; a bad element costs that element.
func (d *decoder) strings(o object, key, field string, max int) []string {
	list, _ := get[[]any](d, o, key, field)
	var out []string
	for i, v := range list {
		if s, ok := v.(string); ok && clean(s, max) {
			out = append(out, s)
		} else {
			d.bad(fmt.Sprintf("%s[%d]", field, i))
		}
	}
	return out
}

func (d *decoder) twoup(o object, t *TwoUp) {
	if v, ok := get[string](d, o, "orientation", "twoup.orientation"); ok {
		if v == OrientSide || v == OrientStack {
			t.Orientation = v
		} else {
			d.bad("twoup.orientation")
		}
	}
	if r, ok := get[object](d, o, "ratio", "twoup.ratio"); ok {
		ratio := func(key string, into *float64) {
			if v, ok := get[float64](d, r, key, "twoup.ratio."+key); ok {
				if v > 0 && v < 1 {
					*into = v
				} else {
					d.bad("twoup.ratio." + key)
				}
			}
		}
		ratio(OrientSide, &t.Ratio.Side)
		ratio(OrientStack, &t.Ratio.Stack)
	}
	if list, ok := get[[]json.RawMessage](d, o, "watch", "twoup.watch"); ok {
		for i, raw := range list {
			if target, ok := decodeTarget(raw); ok {
				t.Watch = append(t.Watch, target)
			} else {
				d.bad(fmt.Sprintf("twoup.watch[%d]", i))
			}
		}
	}
	one := func(key string, into *Target) {
		if raw, ok := o[key]; ok && string(raw) != "null" {
			if target, ok := decodeTarget(raw); ok {
				*into = target
			} else {
				d.bad("twoup." + key)
			}
		}
	}
	one("work", &t.Work)
	one("watching", &t.Watching)
	if modes, ok := get[object](d, o, "work_mode", "twoup.work_mode"); ok {
		for _, name := range slices.Sorted(maps.Keys(modes)) {
			field := "twoup.work_mode." + strconv.Quote(name)
			v, ok := get[string](d, modes, name, field)
			if !ok {
				continue
			}
			if !clean(name, maxName) || (v != ModeMirror && v != ModeTerminal) {
				d.bad(field)
				continue
			}
			if t.WorkMode == nil {
				t.WorkMode = map[string]string{}
			}
			t.WorkMode[name] = v
		}
	}
}

// decodeTarget needs a session; a bad host or time makes the whole target bad,
// because half a target names the wrong session.
func decodeTarget(raw json.RawMessage) (Target, bool) {
	var v struct {
		Session, Host string
		At            time.Time
	}
	if json.Unmarshal(raw, &v) != nil || !clean(v.Session, maxName) || (v.Host != "" && !clean(v.Host, maxName)) {
		return Target{}, false
	}
	return Target{Session: v.Session, Host: v.Host, At: v.At}, true
}

func decodeSlot(raw json.RawMessage) (Slot, bool) {
	var v struct {
		ID         int
		Side, Node string
		Argv       []string
	}
	if json.Unmarshal(raw, &v) != nil || v.ID < 1 || (v.Side != SideWork && v.Side != SideWatch) ||
		(v.Node != "" && !clean(v.Node, maxName)) || len(v.Argv) == 0 {
		return Slot{}, false
	}
	for i, a := range v.Argv {
		// Only the command itself must be non-empty.
		if (a == "" && i > 0) || clean(a, maxCommand) {
			continue
		}
		return Slot{}, false
	}
	return Slot{ID: v.ID, Side: v.Side, Argv: v.Argv, Node: v.Node}, true
}

// encode writes s over old: every key this build knows comes from s, every
// other key of old stays. Entries of a list keep their unknown keys when an
// entry with the same identity is still there.
func encode(s State, old object) ([]byte, error) {
	// Never write what Load would refuse.
	history := State{}
	for _, line := range s.History {
		history.AddHistory(line)
	}

	doc := maps.Clone(old)
	if doc == nil {
		doc = object{}
	}
	var err error
	put := func(o object, key string, v any, present bool) {
		if !present {
			delete(o, key)
			return
		}
		b, e := json.Marshal(v)
		if e != nil {
			err = e
			return
		}
		o[key] = b
	}

	put(doc, "version", Version, true)

	twoup := child(doc, "twoup")
	t := s.TwoUp
	if t.Orientation == OrientSide || t.Orientation == OrientStack {
		put(twoup, "orientation", t.Orientation, true)
	}
	ratio := child(twoup, "ratio")
	if t.Ratio.Side > 0 && t.Ratio.Side < 1 {
		put(ratio, OrientSide, t.Ratio.Side, true)
	}
	if t.Ratio.Stack > 0 && t.Ratio.Stack < 1 {
		put(ratio, OrientStack, t.Ratio.Stack, true)
	}
	put(twoup, "ratio", ratio, true)

	oldTargets := entries(twoup["watch"], targetKey)
	watch := []object{}
	for _, target := range t.Watch {
		if o, ok := targetObject(target, oldTargets); ok {
			watch = append(watch, o)
		}
	}
	put(twoup, "watch", watch, true)
	for key, target := range map[string]Target{"work": t.Work, "watching": t.Watching} {
		o, ok := targetObject(target, entries(wrap(twoup[key]), targetKey))
		put(twoup, key, o, ok)
	}
	modes := map[string]string{}
	for name, mode := range t.WorkMode {
		if clean(name, maxName) && (mode == ModeMirror || mode == ModeTerminal) {
			modes[name] = mode
		}
	}
	put(twoup, "work_mode", modes, len(modes) > 0)
	put(doc, "twoup", twoup, true)

	hosts := child(doc, "hosts")
	favourites := []string{}
	for _, h := range s.Hosts.Favourites {
		if clean(h, maxName) {
			favourites = append(favourites, h)
		}
	}
	put(hosts, "favourites", favourites, true)
	put(doc, "hosts", hosts, true)

	keys := child(doc, "keys")
	put(keys, "leader", s.Keys.Leader, clean(s.Keys.Leader, maxName))
	put(doc, "keys", keys, true)

	oldSlots := entries(doc["slots"], slotKey)
	slots := []object{}
	for _, slot := range s.Slots {
		b, e := json.Marshal(slot)
		if e != nil {
			return nil, e
		}
		if _, ok := decodeSlot(b); !ok {
			continue
		}
		o := maps.Clone(oldSlots[strconv.Itoa(slot.ID)])
		if o == nil {
			o = object{}
		}
		put(o, "id", slot.ID, true)
		put(o, "side", slot.Side, true)
		put(o, "argv", slot.Argv, true)
		put(o, "node", slot.Node, slot.Node != "")
		slots = append(slots, o)
	}
	put(doc, "slots", slots, true)

	lines := history.History
	if lines == nil {
		lines = []string{}
	}
	put(doc, "history", lines, true)
	put(doc, "help_seen", true, s.HelpSeen)

	if err != nil {
		return nil, err
	}
	b, err := json.MarshalIndent(doc, "", "  ")
	if err != nil {
		return nil, err
	}
	return append(b, '\n'), nil
}

// child is a copy of the object at o[key], or an empty one.
func child(o object, key string) object {
	var c object
	if json.Unmarshal(o[key], &c) != nil || c == nil {
		return object{}
	}
	return c
}

// wrap makes a one-element list of a single value.
func wrap(raw json.RawMessage) json.RawMessage {
	if raw == nil {
		return nil
	}
	return slices.Concat(json.RawMessage("["), raw, json.RawMessage("]"))
}

// entries indexes a list of objects by identity.
func entries(raw json.RawMessage, identity func(object) string) map[string]object {
	var list []json.RawMessage
	out := map[string]object{}
	if json.Unmarshal(raw, &list) != nil {
		return out
	}
	for _, item := range list {
		var o object
		if json.Unmarshal(item, &o) == nil && o != nil {
			out[identity(o)] = o
		}
	}
	return out
}

func targetKey(o object) string {
	var session, host string
	_ = json.Unmarshal(o["session"], &session)
	_ = json.Unmarshal(o["host"], &host)
	return session + "\x00" + host
}

func slotKey(o object) string { return string(o["id"]) }

// targetObject is false for the zero target and for names Load would refuse.
func targetObject(t Target, old map[string]object) (object, bool) {
	if !clean(t.Session, maxName) || (t.Host != "" && !clean(t.Host, maxName)) {
		return nil, false
	}
	o := maps.Clone(old[t.Session+"\x00"+t.Host])
	if o == nil {
		o = object{}
	}
	set := func(key string, v any) {
		b, err := json.Marshal(v)
		if err != nil {
			delete(o, key)
			return
		}
		o[key] = b
	}
	set("session", t.Session)
	delete(o, "host")
	if t.Host != "" {
		set("host", t.Host)
	}
	delete(o, "at")
	if !t.At.IsZero() {
		set("at", t.At)
	}
	return o, true
}
