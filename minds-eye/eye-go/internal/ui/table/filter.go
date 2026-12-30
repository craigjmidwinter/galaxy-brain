package table

import (
	"regexp"
	"strings"
)

// Filter is the `/` filter of EPIC-eye-core decision 7: a case-insensitive
// RE2 expression, or, when the text does not compile, a case-insensitive
// literal. A leading '!' inverts it. RE2 runs in linear time, so a hostile
// session name can neither hang nor break it.
type Filter struct {
	text    string // as typed, without the leading '/'
	inverse bool
	re      *regexp.Regexp // nil when literal or empty
	literal string         // lower-cased, when re is nil
}

// ParseFilter reads what was typed after '/'.
func ParseFilter(s string) Filter {
	f := Filter{text: s}
	body := s
	if strings.HasPrefix(body, "!") {
		f.inverse = true
		body = body[1:]
	}
	if body == "" {
		return Filter{text: s}
	}
	if re, err := regexp.Compile("(?i)" + body); err == nil {
		f.re = re
	} else {
		f.literal = strings.ToLower(body)
	}
	return f
}

// Text is the filter as typed.
func (f Filter) Text() string { return f.text }

// Active reports whether the filter hides anything at all.
func (f Filter) Active() bool { return f.re != nil || f.literal != "" }

// Inverse reports a `/!` filter.
func (f Filter) Inverse() bool { return f.inverse }

// Regex reports whether the text compiled as a regular expression.
func (f Filter) Regex() bool { return f.re != nil }

// Reading says how the text is read, for the filter line.
func (f Filter) Reading() string {
	if !f.Active() {
		return ""
	}
	r := "regex"
	if f.re == nil {
		r = "literal (not a valid regex)"
	}
	if f.inverse {
		r = "inverse " + r
	}
	return r
}

// Match reports whether a row whose matchable fields are fields passes.
func (f Filter) Match(fields ...string) bool {
	if !f.Active() {
		return true
	}
	hit := false
	for _, s := range fields {
		if f.re != nil {
			hit = f.re.MatchString(s)
		} else {
			hit = strings.Contains(strings.ToLower(s), f.literal)
		}
		if hit {
			break
		}
	}
	return hit != f.inverse
}
