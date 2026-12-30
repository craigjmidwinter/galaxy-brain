package opener

import (
	"slices"
	"strings"
	"testing"
)

func TestRefused(t *testing.T) {
	for _, raw := range []string{
		"", "http://example.invalid/a", "file:///etc/passwd", "javascript:alert(1)",
		"https://user@example.invalid/", "https://user:pw@example.invalid/",
		"https://example.invalid/a\nb", "https://example.invalid/a b", "https:///nohost",
		"https:example.invalid", "https://:443/", "-h", "https://example.invalid/\x1b]52;c;x\x07",
		"https://example.invalid/‮", "https://example.invalid/" + strings.Repeat("a", 10<<10),
	} {
		ran := false
		o := Opener{Run: func(string, ...string) error { ran = true; return nil }}
		if err := o.Open(raw); err != ErrNotWeb || ran {
			t.Errorf("%.60q: err %v, ran %v", raw, err, ran)
		}
	}
}

func TestOneArgvElement(t *testing.T) {
	const raw = "https://example.invalid/a.png;rm$IFS-rf?x=1&y=`id`"
	for goos, want := range map[string][]string{
		"linux":   {"xdg-open", raw},
		"darwin":  {"open", raw},
		"windows": {"rundll32", "url.dll,FileProtocolHandler", raw},
	} {
		var got []string
		o := Opener{GOOS: goos, Run: func(name string, args ...string) error {
			got = append([]string{name}, args...)
			return nil
		}}
		if err := o.Open(raw); err != nil || !slices.Equal(got, want) {
			t.Errorf("%s: %q, %v", goos, got, err)
		}
	}
}

func TestDisplay(t *testing.T) {
	u, err := Check("https://img.example.invalid/" + strings.Repeat("p", 80) + "?q=1")
	if err != nil {
		t.Fatal(err)
	}
	want := "img.example.invalid/" + strings.Repeat("p", 59) + "…"
	if got := Display(u); got != want {
		t.Fatalf("got %q", got)
	}
}

func TestNonASCIIHostRefused(t *testing.T) {
	for _, raw := range []string{
		"https://ex\u0430mple.invalid/a", // a Cyrillic a
		"https://ex%D0%B0mple.invalid/a",
		"https://b\u00fccher.invalid/",
	} {
		ran := false
		o := Opener{Run: func(string, ...string) error { ran = true; return nil }}
		if err := o.Open(raw); err != ErrHostNotASCII || ran {
			t.Errorf("%q: err %v, ran %v", raw, err, ran)
		}
	}
	for _, raw := range []string{"https://xn--bcher-kva.invalid/", "https://example.invalid/b\u00fccher"} {
		if _, err := Check(raw); err != nil {
			t.Errorf("%q: %v", raw, err)
		}
	}
}
