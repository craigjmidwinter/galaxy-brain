package cred

import (
	"errors"
	"strings"
	"testing"
)

// EC-11 replaces this with the real store's tests.
func TestStub(t *testing.T) {
	s, err := Open(Options{Transport: TransportDoor})
	if err != nil {
		t.Fatal(err)
	}
	for _, err := range []error{s.Put("d", []byte("x")), func() error { _, err := s.Bearer(); return err }(), s.Delete()} {
		if !errors.Is(err, ErrNotBuilt) || !errors.Is(err, ErrUnavailable) || !strings.Contains(err.Error(), "EC-11") {
			t.Errorf("got %v", err)
		}
	}
}
