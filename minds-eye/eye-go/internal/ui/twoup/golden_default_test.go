//go:build !readonly

package twoup

// goldenName is the golden file of a frame in this build (golden_readonly_test.go).
func goldenName(name string) string { return name }
