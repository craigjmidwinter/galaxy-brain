package mirror

import (
	"regexp"
	"strings"

	"galaxy-brain.invalid/minds-eye/eye-go/internal/ui/table"
)

// finder reads a `/` filter the way the table does (table.ParseFilter): a case-insensitive RE2
// expression, or a case-insensitive literal when it does not compile. It returns the byte ranges
// of the matches in a line. RE2 is linear, so a hostile screen cannot hang a search.
func finder(f table.Filter) func(string) [][]int {
	body := strings.TrimPrefix(f.Text(), "!")
	if f.Regex() {
		if re, err := regexp.Compile("(?i)" + body); err == nil {
			return func(s string) [][]int {
				var out [][]int
				for _, r := range re.FindAllStringIndex(s, maxMatches) {
					if r[1] > r[0] { // an empty match highlights nothing
						out = append(out, r)
					}
				}
				return out
			}
		}
	}
	lit := strings.ToLower(body)
	return func(s string) [][]int {
		var out [][]int
		if lit == "" {
			return nil
		}
		low := strings.ToLower(s)
		if len(low) != len(s) {
			low = asciiLower(s) // keep byte offsets: fold ASCII only
		}
		for i := 0; i < len(low) && len(out) < maxMatches; {
			j := strings.Index(low[i:], lit)
			if j < 0 {
				break
			}
			out = append(out, []int{i + j, i + j + len(lit)})
			i += j + len(lit)
		}
		return out
	}
}

func asciiLower(s string) string {
	b := []byte(s)
	for i, c := range b {
		if c >= 'A' && c <= 'Z' {
			b[i] = c + 'a' - 'A'
		}
	}
	return string(b)
}
