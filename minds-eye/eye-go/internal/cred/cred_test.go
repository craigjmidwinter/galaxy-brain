package cred

import (
	"errors"
	"fmt"
	"strings"
	"testing"
)

func TestCheckPut(t *testing.T) {
	const secret = "eye1.lab.SECRETsecretSECRETsecretSECRETsecretSECRET0"
	if err := CheckPut("lab-eye_2", []byte(secret)); err != nil {
		t.Fatal(err)
	}
	bad := []struct{ device, secret string }{
		{"", secret}, {"a/b", secret}, {"a.b", secret}, {"..", secret}, {strings.Repeat("a", 65), secret},
		{"d", ""}, {"d", secret + "\r\nX: y"}, {"d", "a b"}, {"d", strings.Repeat("a", 513)},
		{secret, secret}, // a swapped argument must not be echoed
	}
	for _, c := range bad {
		err := CheckPut(c.device, []byte(c.secret))
		if !errors.Is(err, ErrInvalid) {
			t.Errorf("CheckPut(%d bytes, %d bytes) = %v, want ErrInvalid", len(c.device), len(c.secret), err)
		} else if strings.Contains(err.Error(), "SECRET") {
			t.Errorf("the error quotes the input: %v", err)
		}
	}
}

func TestStemdHost(t *testing.T) {
	s, err := Open(Options{Transport: TransportUnix})
	if err != nil {
		t.Fatal(err)
	}
	if b, err := s.Bearer(); len(b) != 0 || !errors.Is(err, ErrNoCredential) {
		t.Errorf("Bearer = %d bytes, %v", len(b), err)
	}
	if err := s.Put("d", []byte("x")); err == nil {
		t.Error("Put succeeded on the stemd host")
	}
	if err := s.Delete(); err != nil {
		t.Error(err)
	}
	info := s.Describe()
	if info.Transport != TransportUnix || info.Backend != BackendNone || info.Present || !info.ReadOnly {
		t.Errorf("Describe = %+v", info)
	}
}

func TestOpenUnknownTransport(t *testing.T) {
	if _, err := Open(Options{Transport: "tcp"}); err == nil {
		t.Error("no error")
	}
}

func TestRefusedError(t *testing.T) {
	err := fmt.Errorf("x: %w", &RefusedError{Location: "/p", Reason: "why"})
	if !errors.Is(err, ErrRefused) || errors.Is(err, ErrNoCredential) {
		t.Errorf("errors.Is wrong for %v", err)
	}
}
