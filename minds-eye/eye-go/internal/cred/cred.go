// Package cred is the device credential store (EPIC-eye-core decision 11), one file per OS.
//
// A Store holds at most one credential: the bearer token `eye-go pair` made (eye1.<device>.<43>),
// kept as opaque bytes. Put replaces whatever is held, also one stored under another device name,
// because Bearer takes no name: an OS file must be able to find the one item without being told it.
//
// Every OS file (cred_linux.go, cred_darwin.go, cred_windows.go) provides exactly one function,
//
//	func openOS(opts Options) (Store, error)
//
// and the Store it returns obeys these rules:
//
//   - Put refuses bad input with CheckPut before touching the store, and neither keeps nor changes
//     the caller's slice.
//   - Bearer returns a fresh copy on every call (the door transport zeroes it). With nothing
//     stored it returns ErrNoCredential. It never falls back to a weaker place to keep or read the
//     secret.
//   - Delete removes the credential. With nothing stored it returns nil.
//   - Describe fills Backend, Transport (TransportDoor), Location, Protection, Device, Present,
//     Problem, ReadOnly and ReadOnlyReason. It never returns the secret or anything derived from it,
//     and it works when the store cannot be read (Problem says why).
//   - No error text, Location, Protection or formatted value holds the secret. Errors from the OS
//     are reported by code or name, never with the data that was passed in.
//   - A store that cannot work at all here (no Keychain from a CGO_ENABLED=0 build, decision 11's
//     fallback not yet built) returns errors that match ErrUnavailable and says so in Problem.
//   - Options.NoAgentsHere is Linux's rule only; macOS and Windows ignore it.
//
// The stemd host has no credential at all: None (cred_none.go), chosen by Options.Transport.
//
// The read-only build does not link this package.
package cred

import (
	"errors"
	"fmt"
)

// Store is one machine's credential store. It satisfies stemd.BearerSource.
type Store interface {
	// Put stores secret as device's credential, replacing any held.
	Put(device string, secret []byte) error
	// Bearer is the stored credential; the slice is the caller's.
	Bearer() ([]byte, error)
	// Delete removes the stored credential.
	Delete() error
	// Describe says where the credential is kept and how it is protected, never the secret.
	Describe() Info
}

// Backend is the kind of place a credential is kept.
type Backend string

const (
	BackendNone     Backend = "none"     // the stemd host
	BackendFile     Backend = "file"     // Linux
	BackendKeychain Backend = "keychain" // macOS
	BackendCredMan  Backend = "credman"  // Windows Credential Manager
)

// The transports, spelled as config.json spells them.
const (
	TransportUnix = "unix"
	TransportDoor = "door"
)

// Info is what `eye-go doctor` prints about the store.
type Info struct {
	Backend Backend
	// Transport is the transport this credential goes with: TransportUnix (no credential) or
	// TransportDoor.
	Transport string
	// Location is the file path or the OS item's name.
	Location string
	// Protection is one line on what keeps others from reading it.
	Protection string
	// Device is the name the stored credential was put under; "" with none.
	Device string
	// Present is true when a credential is stored and Bearer would return it. Asking must not
	// raise an OS prompt: a store that cannot know without one reports the item's existence.
	Present bool
	// Problem is why the store cannot be read or used; "" when nothing is wrong. Nothing stored is
	// not a problem.
	Problem string
	// ReadOnly is true when this machine may hold an eye-read credential at most: eye-act must not
	// be requested or used with it. ReadOnlyReason then says why.
	ReadOnly       bool
	ReadOnlyReason string
	// NoAgentsHere is Linux's marker: the operator stated at pairing that no agent sessions run
	// here for this user (`eye-go pair --no-agents-here`). The eye cannot verify it.
	NoAgentsHere bool
}

// Options selects and configures a store.
type Options struct {
	// Transport is config.json's transport. TransportUnix is the stemd host: None. TransportDoor,
	// or "" (pairing, before config.json exists), is this OS's store.
	Transport string
	// NoAgentsHere is `pair --no-agents-here`. Only Put reads it: it is recorded with the
	// credential, and every later Open reads the record, not this field. A Put without it (a
	// rotation, say) records its absence.
	NoAgentsHere bool
}

// Open is the store for this OS and configuration.
func Open(opts Options) (Store, error) {
	switch opts.Transport {
	case TransportUnix:
		return None(), nil
	case TransportDoor, "":
		return openOS(opts)
	}
	return nil, errors.New("cred: unknown transport (want unix or door)")
}

var (
	// ErrNoCredential: nothing is stored.
	ErrNoCredential = errors.New("cred: no credential stored (run eye-go pair)")
	// ErrRefused: something is stored but is not safe to use. The error is a *RefusedError.
	ErrRefused = errors.New("cred: the credential store is refused")
	// ErrUnavailable: this build or machine has no usable store.
	ErrUnavailable = errors.New("cred: no usable credential store")
	// ErrNotBuilt: this OS's store is a later story. It also matches ErrUnavailable.
	ErrNotBuilt = fmt.Errorf("%w: not built yet", ErrUnavailable)
	// ErrInvalid: Put was given a device name or secret it will not store.
	ErrInvalid = errors.New("cred: invalid")
)

// RefusedError is a store the eye will not read, and why.
type RefusedError struct {
	Location string
	Reason   string
}

func (e *RefusedError) Error() string { return "cred: refusing " + e.Location + ": " + e.Reason }

// Is makes errors.Is(err, ErrRefused) true.
func (e *RefusedError) Is(target error) bool { return target == ErrRefused }

const (
	maxDevice = 64
	maxSecret = 512
)

// CheckPut is every store's input rule: a device name of 1 to 64 ASCII letters, digits, '-' or
// '_', and a secret of 1 to 512 printable ASCII bytes with no space (it goes into a header).
func CheckPut(device string, secret []byte) error {
	if !validDevice(device) {
		return fmt.Errorf("%w: a device name is 1 to %d letters, digits, - or _", ErrInvalid, maxDevice)
	}
	if !validSecret(secret) {
		return fmt.Errorf("%w: the secret is not a token", ErrInvalid)
	}
	return nil
}

func validDevice(s string) bool {
	if len(s) == 0 || len(s) > maxDevice {
		return false
	}
	for _, c := range []byte(s) {
		if !(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '-' || c == '_') {
			return false
		}
	}
	return true
}

func validSecret(b []byte) bool {
	if len(b) == 0 || len(b) > maxSecret {
		return false
	}
	for _, c := range b {
		if c <= ' ' || c > '~' {
			return false
		}
	}
	return true
}
