package stemd

import (
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"reflect"
	"testing"
)

func decodeRequest(t *testing.T, fields string) Request {
	t.Helper()
	var v Requests
	if err := json.Unmarshal([]byte(`{"requests":[{"id":"a1","text":"q"`+fields+`}]}`), &v); err != nil {
		t.Fatalf("%s: %v", fields, err)
	}
	r := v.Requests[0]
	if r.ID != "a1" || r.Text != "q" {
		t.Fatalf("%s: the item was lost: %+v", fields, r)
	}
	return r
}

func TestRequestFields(t *testing.T) {
	r := decodeRequest(t, `,"image":"https://x.test/a.png","option_images":[null,"https://x.test/b.png",""],
		"spec":{"target":"demo-build","action":"restart it","value":"ignored"},"snoozed_until":1798000000,
		"priority":{"level":"high","basis":"external-deadline","due":"2026-12-24T09:00:00Z",
		"waiting_on":"the shop","asserted_by":"demo-shop"},"session":"demo-build","host":"fabric"`)
	want := Request{
		ID: "a1", Text: "q",
		Image:        Some(Text("https://x.test/a.png")),
		OptionImages: Some([]Text{"", "https://x.test/b.png", ""}),
		Spec:         Some(Spec{Target: Some(Name("demo-build")), Action: Some(Text("restart it"))}),
		SnoozedUntil: Some(int64(1798000000)),
		Priority: Some(Priority{Level: Some(Name("high")), Basis: Some(Name("external-deadline")),
			Due: Some(Name("2026-12-24T09:00:00Z")), WaitingOn: Some(Text("the shop")),
			AssertedBy: Some(Name("demo-shop"))}),
		Session: Some(Name("demo-build")),
		Host:    Some(Name("fabric")),
	}
	if !reflect.DeepEqual(r, want) {
		t.Errorf("got %+v\nwant %+v", r, want)
	}

	r = decodeRequest(t, `,"spec":{"name":"api key","sink":"vault:demo"},"priority":3`)
	if r.Spec != Some(Spec{Name: Some(Text("api key")), Sink: Some(Text("vault:demo"))}) {
		t.Errorf("enter-secret spec = %+v", r.Spec)
	}
	if r.Priority != Some(Priority{Rank: Some(3)}) {
		t.Errorf("integer priority = %+v", r.Priority)
	}

	// A bad key of spec or priority leaves the others.
	r = decodeRequest(t, `,"spec":{"target":7,"action":"a"},"priority":{"level":[],"basis":"failure"}`)
	if r.Spec != Some(Spec{Action: Some(Text("a"))}) || r.Priority != Some(Priority{Basis: Some(Name("failure"))}) {
		t.Errorf("partial = %+v %+v", r.Spec, r.Priority)
	}
}

func TestRequestFieldsAbsentAndMalformed(t *testing.T) {
	bare := Request{ID: "a1", Text: "q"}
	for _, fields := range []string{
		``,
		`,"image":null,"option_images":null,"spec":null,"snoozed_until":null,"priority":null,"session":null,"host":null`,
		`,"image":5`,
		`,"image":{"url":"x"}`,
		`,"option_images":"x"`,
		`,"option_images":["x",5]`,
		`,"spec":"x"`,
		`,"spec":[1]`,
		`,"snoozed_until":"soon"`,
		`,"snoozed_until":1.5`,
		`,"priority":"high"`,
		`,"priority":1.5`,
		`,"priority":[1]`,
		`,"priority":true`,
		`,"session":5`,
		`,"host":["x"]`,
	} {
		if r := decodeRequest(t, fields); !reflect.DeepEqual(r, bare) {
			t.Errorf("%s: %+v, want every new field unknown", fields, r)
		}
	}
}

func TestDecidedOutcomeAndBy(t *testing.T) {
	for _, tc := range []struct {
		fields      string
		outcome, by Opt[Name]
	}{
		{``, Opt[Name]{}, Opt[Name]{}},
		{`,"outcome":"answered","by":"operator"`, Some(Name("answered")), Some(Name("operator"))},
		{`,"outcome":"withdrawn","by":null`, Some(Name("withdrawn")), Opt[Name]{}},
		{`,"outcome":1,"by":{}`, Opt[Name]{}, Opt[Name]{}},
	} {
		var v Decided
		if err := json.Unmarshal([]byte(`{"decided":[{"id":"d1"`+tc.fields+`}]}`), &v); err != nil {
			t.Fatalf("%s: %v", tc.fields, err)
		}
		if d := v.Decided[0]; d.ID != "d1" || d.Outcome != tc.outcome || d.By != tc.by {
			t.Errorf("%s: %+v", tc.fields, d)
		}
	}
}

func TestStatusErrorKind(t *testing.T) {
	for _, tc := range []struct {
		status     int
		body       string
		code, kind Name
	}{
		{503, `{"available":false,"kind":"asks","error":"cannot read"}`, "", "asks"},
		{503, `{"available":false}`, "", ""},
		{503, `{"code":"busy","kind":7}`, "busy", ""},
		{503, `{"kind":"\u001b[31mpwned"}`, "", ""},
		{503, `not json`, "", ""},
		{500, `{"kind":"asks"}`, "", ""},
	} {
		h := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.URL.Path == "/api/health" {
				io.WriteString(w, `{"ok":true,"door":"unix","conductor":true}`)
				return
			}
			w.WriteHeader(tc.status)
			io.WriteString(w, tc.body)
		})
		c, ctx := fakeClient(t, h, fast())
		_, err := c.Asks(ctx)
		var se *StatusError
		if !errors.As(err, &se) || se.Status != tc.status || se.Code != tc.code || se.Kind != tc.kind {
			t.Errorf("%d %s: %+v", tc.status, tc.body, err)
		}
	}
}

func TestAskSnoozedUntil(t *testing.T) {
	var a Asks
	if err := json.Unmarshal([]byte(`{"asks":[{"id":"a1","snoozed_until":1797999999},{"id":"a2"},{"id":"a3","snoozed_until":"soon"}]}`), &a); err != nil {
		t.Fatal(err)
	}
	if len(a.Asks) != 3 || a.Asks[0].SnoozedUntil != Some(int64(1797999999)) || a.Asks[1].SnoozedUntil.OK || a.Asks[2].SnoozedUntil.OK {
		t.Fatalf("%+v", a.Asks)
	}
}
