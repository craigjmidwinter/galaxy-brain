package cred

import (
	"bytes"
	"encoding/base64"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"golang.org/x/sys/unix"
)

const token = "eye1.lab.SECRETsecretSECRETsecretSECRETsecretSECRET0"

// open is a store under a fresh temp HOME.
func open(t *testing.T, opts Options) (Store, string) {
	t.Helper()
	home := t.TempDir()
	t.Setenv("HOME", home)
	s, err := Open(opts)
	if err != nil {
		t.Fatal(err)
	}
	return s, filepath.Join(home, ".config", "eye")
}

func put(t *testing.T, s Store) {
	t.Helper()
	if err := s.Put("lab", []byte(token)); err != nil {
		t.Fatal(err)
	}
}

// noSecret fails if v, however it is printed, shows the token or its stored encoding.
func noSecret(t *testing.T, v any) {
	t.Helper()
	for _, f := range []string{"%v", "%+v", "%#v", "%s"} {
		out := fmt.Sprintf(f, v)
		if strings.Contains(out, "SECRET") || strings.Contains(out, base64.StdEncoding.EncodeToString([]byte(token))[:16]) {
			t.Errorf("%s shows the secret: %s", f, out)
		}
	}
}

func wantRefused(t *testing.T, s Store, reason string) {
	t.Helper()
	b, err := s.Bearer()
	if len(b) != 0 || !errors.Is(err, ErrRefused) || !strings.Contains(err.Error(), reason) {
		t.Errorf("Bearer = %d bytes, %v; want a refusal saying %q", len(b), err, reason)
	}
	noSecret(t, err)
	info := s.Describe()
	if info.Present || !info.ReadOnly || !strings.Contains(info.Problem, reason) {
		t.Errorf("Describe = %+v", info)
	}
	noSecret(t, info)
}

func mode(t *testing.T, path string) os.FileMode {
	t.Helper()
	fi, err := os.Lstat(path)
	if err != nil {
		t.Fatal(err)
	}
	return fi.Mode().Perm()
}

func TestRoundTrip(t *testing.T) {
	s, dir := open(t, Options{})

	if _, err := s.Bearer(); !errors.Is(err, ErrNoCredential) {
		t.Fatalf("empty store: %v", err)
	}
	if info := s.Describe(); info.Present || info.Problem != "" || !info.ReadOnly {
		t.Errorf("empty store: %+v", info)
	}
	if err := s.Delete(); err != nil {
		t.Fatalf("delete of nothing: %v", err)
	}

	// The modes must not depend on the umask.
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	old := unix.Umask(0o277)
	defer unix.Umask(old)
	secret := []byte(token)
	if err := s.Put("lab", secret); err != nil {
		t.Fatal(err)
	}
	if string(secret) != token {
		t.Error("Put changed the caller's slice")
	}
	file := filepath.Join(dir, "credential")
	if m := mode(t, file); m != 0o600 {
		t.Errorf("file mode %04o", m)
	}
	if m := mode(t, dir); m != 0o700 {
		t.Errorf("dir mode %04o", m)
	}
	a, err := s.Bearer()
	if err != nil || string(a) != token {
		t.Fatalf("Bearer: %d bytes, %v", len(a), err)
	}
	clear(a)
	if b, _ := s.Bearer(); string(b) != token {
		t.Error("Bearer does not return a fresh copy")
	}

	// Another name replaces it; only the one file is left.
	other := []byte("eye1.lab2.other")
	if err := s.Put("lab2", other); err != nil {
		t.Fatal(err)
	}
	if b, _ := s.Bearer(); !bytes.Equal(b, other) {
		t.Error("Put did not replace")
	}
	if names, err := os.ReadDir(dir); err != nil || len(names) != 1 {
		t.Errorf("directory holds %v (%v)", names, err)
	}

	if err := s.Delete(); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Bearer(); !errors.Is(err, ErrNoCredential) {
		t.Errorf("after delete: %v", err)
	}
}

func TestDescribeAndMarker(t *testing.T) {
	s, dir := open(t, Options{})
	put(t, s)
	info := s.Describe()
	if info.Backend != BackendFile || info.Transport != TransportDoor || info.Device != "lab" || !info.Present ||
		info.Location != filepath.Join(dir, "credential") || info.Protection == "" || info.Problem != "" {
		t.Errorf("Describe = %+v", info)
	}
	if info.NoAgentsHere || !info.ReadOnly || !strings.Contains(info.ReadOnlyReason, "--no-agents-here") {
		t.Errorf("without the marker: %+v", info)
	}
	noSecret(t, info)
	noSecret(t, s)

	marked, err := Open(Options{NoAgentsHere: true})
	if err != nil {
		t.Fatal(err)
	}
	// Opening with the option records nothing.
	if marked.Describe().NoAgentsHere {
		t.Error("the option was reported before Put")
	}
	put(t, marked)
	// A later run, without the option, reads the record.
	if info := s.Describe(); !info.NoAgentsHere || info.ReadOnly || info.ReadOnlyReason != "" {
		t.Errorf("with the marker: %+v", info)
	}
	// A rotation without it drops it.
	put(t, s)
	if info := marked.Describe(); info.NoAgentsHere || !info.ReadOnly {
		t.Errorf("after a Put without the option: %+v", info)
	}
}

func TestRefuseFileMode(t *testing.T) {
	for _, m := range []os.FileMode{0o640, 0o604, 0o644, 0o660, 0o700, 0o400, 0o600 | os.ModeSetuid} {
		s, dir := open(t, Options{})
		put(t, s)
		if err := os.Chmod(filepath.Join(dir, "credential"), m); err != nil {
			t.Fatal(err)
		}
		wantRefused(t, s, "want 0600")
		if err := s.Delete(); err != nil {
			t.Errorf("delete of a refused file: %v", err)
		}
	}
}

func TestRefuseSymlink(t *testing.T) {
	s, dir := open(t, Options{})
	put(t, s)
	file, target := filepath.Join(dir, "credential"), filepath.Join(t.TempDir(), "elsewhere")
	if err := os.Rename(file, target); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, file); err != nil {
		t.Fatal(err)
	}
	wantRefused(t, s, "symlink")

	// Put replaces the link and never writes through it.
	before, _ := os.ReadFile(target)
	if err := s.Put("lab", []byte("eye1.lab.new")); err != nil {
		t.Fatal(err)
	}
	if after, _ := os.ReadFile(target); !bytes.Equal(before, after) {
		t.Error("Put wrote through the link")
	}
	if b, err := s.Bearer(); string(b) != "eye1.lab.new" {
		t.Errorf("after Put: %v", err)
	}
}

func TestRefuseSymlinkedDir(t *testing.T) {
	s, dir := open(t, Options{})
	put(t, s)
	real := dir + "-real"
	if err := os.Rename(dir, real); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(real, dir); err != nil {
		t.Fatal(err)
	}
	wantRefused(t, s, "symlink")
	if err := s.Put("lab", []byte(token)); !errors.Is(err, ErrRefused) {
		t.Errorf("Put: %v", err)
	}
	if err := s.Delete(); !errors.Is(err, ErrRefused) {
		t.Errorf("Delete: %v", err)
	}
}

func TestRefuseWritableDir(t *testing.T) {
	for _, m := range []os.FileMode{0o770, 0o702, 0o777, 0o777 | os.ModeSticky} {
		s, dir := open(t, Options{})
		put(t, s)
		if err := os.Chmod(dir, m); err != nil {
			t.Fatal(err)
		}
		wantRefused(t, s, "others can write")
		// Put tightens our own directory, and the new file is good.
		put(t, s)
		if got := mode(t, dir); got != 0o700 {
			t.Errorf("after Put the directory is %04o", got)
		}
		if _, err := s.Bearer(); err != nil {
			t.Error(err)
		}
	}
}

func TestRefuseNotOwned(t *testing.T) {
	// A test cannot chown without root, so the store is told it is another user.
	s, _ := open(t, Options{})
	put(t, s)
	s.(*fileStore).euid++
	wantRefused(t, s, "not owned")
	if err := s.Put("lab", []byte(token)); !errors.Is(err, ErrRefused) {
		t.Errorf("Put: %v", err)
	}
	// The file's own owner check, apart from the directory's.
	st := unix.Stat_t{Mode: unix.S_IFREG | 0o600, Uid: 1000}
	if fileProblem(st, 1000) != "" || !strings.Contains(fileProblem(st, 1001), "not owned") {
		t.Error("fileProblem does not check the owner")
	}
}

func TestRefuseNotRegular(t *testing.T) {
	s, dir := open(t, Options{})
	put(t, s)
	file := filepath.Join(dir, "credential")
	if err := os.Remove(file); err != nil {
		t.Fatal(err)
	}
	if err := unix.Mkfifo(file, 0o600); err != nil {
		t.Fatal(err)
	}
	wantRefused(t, s, "not a regular file") // and does not hang
}

func TestRefuseContent(t *testing.T) {
	s, dir := open(t, Options{})
	put(t, s)
	file := filepath.Join(dir, "credential")
	for _, body := range []string{"", token, `{"v":1,"secret":"` + token + `"}`,
		`{"v":2,"device":"lab","secret":"eA=="}`, strings.Repeat(" ", maxFile+1)} {
		if err := os.WriteFile(file, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		wantRefused(t, s, "not a credential file")
	}
}

func TestNoHome(t *testing.T) {
	for _, home := range []string{"", "relative"} {
		t.Setenv("HOME", home)
		if _, err := Open(Options{}); !errors.Is(err, ErrUnavailable) {
			t.Errorf("HOME=%q: %v", home, err)
		}
	}
}
