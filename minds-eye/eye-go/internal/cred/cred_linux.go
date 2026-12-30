package cred

// Decision 11's Linux rule: ~/.config/eye/credential, 0600, in a 0700 directory. The file is JSON
// holding the token and, beside it in the same atomic write, the device name and the
// --no-agents-here marker.

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"

	"golang.org/x/sys/unix"
)

const (
	fileName    = "credential"
	fileVersion = 1
	maxFile     = 4096

	protection     = "file 0600 owned by this user, in a 0700 directory; any process running as this user can read it"
	readOnlyReason = "eye-read only: pairing did not record --no-agents-here (no agent sessions for this user on this host)"
)

type record struct {
	Version      int    `json:"v"`
	Device       string `json:"device"`
	NoAgentsHere bool   `json:"no_agents_here"`
	Secret       []byte `json:"secret"`
}

type fileStore struct {
	dir          string
	noAgentsHere bool
	euid         uint32 // replaced by tests
}

func openOS(opts Options) (Store, error) {
	home, err := os.UserHomeDir()
	if err != nil || !filepath.IsAbs(home) {
		return nil, fmt.Errorf("%w: HOME is not set to an absolute path", ErrUnavailable)
	}
	return &fileStore{
		dir:          filepath.Join(home, ".config", "eye"),
		noAgentsHere: opts.NoAgentsHere,
		euid:         uint32(os.Geteuid()),
	}, nil
}

func (s *fileStore) path() string { return filepath.Join(s.dir, fileName) }

func (s *fileStore) refused(path, reason string) error {
	return &RefusedError{Location: path, Reason: reason}
}

// openDir opens the store's directory itself, never a link to one.
func (s *fileStore) openDir() (int, unix.Stat_t, error) {
	var st unix.Stat_t
	fd, err := unix.Open(s.dir, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		switch {
		case errors.Is(err, unix.ENOENT):
			return -1, st, ErrNoCredential
		case errors.Is(err, unix.ELOOP), errors.Is(err, unix.ENOTDIR):
			return -1, st, s.refused(s.dir, "is a symlink or not a directory")
		}
		return -1, st, fmt.Errorf("cred: open %s: %w", s.dir, err)
	}
	if err := unix.Fstat(fd, &st); err != nil {
		unix.Close(fd)
		return -1, st, fmt.Errorf("cred: stat %s: %w", s.dir, err)
	}
	return fd, st, nil
}

// dirProblem is why a file in this directory is not to be believed; "" if it is.
func dirProblem(st unix.Stat_t, euid uint32) string {
	switch {
	case st.Uid != euid:
		return "the directory is not owned by this user"
	case st.Mode&0o022 != 0:
		return fmt.Sprintf("others can write the directory (mode %04o, want 0700)", st.Mode&0o7777)
	}
	return ""
}

func fileProblem(st unix.Stat_t, euid uint32) string {
	switch {
	case st.Mode&unix.S_IFMT != unix.S_IFREG:
		return "not a regular file"
	case st.Uid != euid:
		return "not owned by this user"
	case st.Mode&0o7777 != 0o600:
		return fmt.Sprintf("mode %04o, want 0600", st.Mode&0o7777)
	}
	return ""
}

// read returns the record after every check. The caller owns rec.Secret.
func (s *fileStore) read() (record, error) {
	var rec record
	dirfd, dst, err := s.openDir()
	if err != nil {
		return rec, err
	}
	defer unix.Close(dirfd)
	if why := dirProblem(dst, s.euid); why != "" {
		return rec, s.refused(s.dir, why)
	}
	// O_NONBLOCK: a FIFO planted at the path must not hang the eye.
	fd, err := unix.Openat(dirfd, fileName, unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0)
	if err != nil {
		switch {
		case errors.Is(err, unix.ENOENT):
			return rec, ErrNoCredential
		case errors.Is(err, unix.ELOOP):
			return rec, s.refused(s.path(), "is a symlink")
		}
		return rec, fmt.Errorf("cred: open %s: %w", s.path(), err)
	}
	f := os.NewFile(uintptr(fd), s.path())
	defer f.Close()
	var st unix.Stat_t
	if err := unix.Fstat(fd, &st); err != nil {
		return rec, fmt.Errorf("cred: stat %s: %w", s.path(), err)
	}
	if why := fileProblem(st, s.euid); why != "" {
		return rec, s.refused(s.path(), why)
	}
	raw, err := io.ReadAll(io.LimitReader(f, maxFile+1))
	defer clear(raw)
	if err != nil {
		return rec, fmt.Errorf("cred: read %s: %w", s.path(), err)
	}
	// The decoder's error is dropped: it can quote the file.
	if len(raw) > maxFile || json.Unmarshal(raw, &rec) != nil ||
		rec.Version != fileVersion || CheckPut(rec.Device, rec.Secret) != nil {
		clear(rec.Secret)
		return record{}, s.refused(s.path(), "not a credential file this eye wrote (run eye-go pair --rotate)")
	}
	return rec, nil
}

func (s *fileStore) Bearer() ([]byte, error) {
	rec, err := s.read()
	if err != nil {
		return nil, err
	}
	return rec.Secret, nil
}

// Put writes a temporary file at 0600 and renames it over the credential. The directory is made,
// or tightened, to 0700. A directory that is a link, or another user's, is refused.
func (s *fileStore) Put(device string, secret []byte) error {
	if err := CheckPut(device, secret); err != nil {
		return err
	}
	if err := os.MkdirAll(s.dir, 0o700); err != nil {
		return fmt.Errorf("cred: %w", err)
	}
	dirfd, dst, err := s.openDir()
	if err != nil {
		return err
	}
	defer unix.Close(dirfd)
	if dst.Uid != s.euid {
		return s.refused(s.dir, dirProblem(dst, s.euid))
	}
	if err := unix.Fchmod(dirfd, 0o700); err != nil {
		return fmt.Errorf("cred: chmod %s: %w", s.dir, err)
	}

	raw, err := json.Marshal(record{fileVersion, device, s.noAgentsHere, secret})
	if err != nil {
		return errors.New("cred: cannot encode the credential")
	}
	defer clear(raw)

	var nonce [8]byte
	if _, err := rand.Read(nonce[:]); err != nil {
		return fmt.Errorf("cred: %w", err)
	}
	tmp := "." + fileName + "-" + hex.EncodeToString(nonce[:])
	fd, err := unix.Openat(dirfd, tmp, unix.O_WRONLY|unix.O_CREAT|unix.O_EXCL|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return fmt.Errorf("cred: create in %s: %w", s.dir, err)
	}
	f := os.NewFile(uintptr(fd), filepath.Join(s.dir, tmp))
	defer unix.Unlinkat(dirfd, tmp, 0) // gone already once renamed
	err = f.Chmod(0o600)               // whatever the umask took
	if err == nil {
		_, err = f.Write(raw)
	}
	if err == nil {
		err = f.Sync()
	}
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err == nil {
		err = unix.Renameat(dirfd, tmp, dirfd, fileName)
	}
	if err != nil {
		return fmt.Errorf("cred: write %s: %w", s.path(), err)
	}
	if err := unix.Fsync(dirfd); err != nil {
		return fmt.Errorf("cred: sync %s: %w", s.dir, err)
	}
	return nil
}

// Delete unlinks the credential, whatever its mode: removing a bad one is always safe. A link at
// the path is removed, not followed.
func (s *fileStore) Delete() error {
	dirfd, _, err := s.openDir()
	if errors.Is(err, ErrNoCredential) {
		return nil
	}
	if err != nil {
		return err
	}
	defer unix.Close(dirfd)
	if err := unix.Unlinkat(dirfd, fileName, 0); err != nil && !errors.Is(err, unix.ENOENT) {
		return fmt.Errorf("cred: remove %s: %w", s.path(), err)
	}
	return nil
}

// Describe reports the marker the stored credential was put with. With none stored, or one that
// is refused, the machine is read-only.
func (s *fileStore) Describe() Info {
	info := Info{
		Backend:    BackendFile,
		Transport:  TransportDoor,
		Location:   s.path(),
		Protection: protection,
	}
	rec, err := s.read()
	clear(rec.Secret)
	switch {
	case err == nil:
		info.Present = true
		info.Device = rec.Device
		info.NoAgentsHere = rec.NoAgentsHere
	case !errors.Is(err, ErrNoCredential):
		info.Problem = err.Error()
	}
	if !info.NoAgentsHere {
		info.ReadOnly = true
		info.ReadOnlyReason = readOnlyReason
	}
	return info
}
