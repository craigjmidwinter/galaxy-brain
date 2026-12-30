//go:build readonly

package twoup

import "galaxy-brain.invalid/minds-eye/eye-go/internal/ui/fleet"

// Under the readonly tag the package's tests run as the readonly build does (cmd/eye-go's
// readonly.go): the fleet has no `s` row verb.
func init() { fleet.ReadOnlyBuild = true }

// goldenName is the golden file of a frame in this build: the frames that list the fleet's row
// verbs differ here and have their own typed file.
func goldenName(name string) string {
	if name == "screen6_160x48" || name == "screen6_100x30" {
		return name + "_readonly"
	}
	return name
}
