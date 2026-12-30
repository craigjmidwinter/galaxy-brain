//go:build readonly

package fleet

// Under the readonly tag the package's tests run as the readonly build does (cmd/eye-go's
// readonly.go): no `s` row verb.
func init() { ReadOnlyBuild = true }

// goldenName is the golden file of a frame in this build: the frames that list the fleet's row
// verbs differ here and have their own typed file.
func goldenName(name string) string {
	if name == "fleet_160x48" || name == "fleet_80x24" {
		return name + "_readonly"
	}
	return name
}
