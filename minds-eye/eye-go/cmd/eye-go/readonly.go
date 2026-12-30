//go:build readonly

package main

import "galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"

// The readonly build (RO-11): no package that can issue a POST is linked
// (tools/eye_readonly_symbols.sh checks it) and the header leads with RO. `--version` lists the
// tag by itself. The fleet lists no `s` (send) row verb (RO-90).
func init() {
	headerMark = "RO"
	fleet.ReadOnlyBuild = true
}
