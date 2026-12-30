// Package stemd is a stand-in for the client's types, for the lint's scratch views.
package stemd

type (
	Name string
	Text string
)

type Row struct {
	Session Name
	Summary Text
	Ctx     int
}
