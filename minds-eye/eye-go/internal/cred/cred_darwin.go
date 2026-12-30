package cred

import "fmt"

// A stub until EC-10 replaces this file: it stores and returns nothing.
type stubStore struct{}

var errStub = fmt.Errorf("cred: macOS Keychain store: %w (EC-10)", ErrNotBuilt)

func openOS(Options) (Store, error) { return stubStore{}, nil }

func (stubStore) Put(string, []byte) error { return errStub }
func (stubStore) Bearer() ([]byte, error)  { return nil, errStub }
func (stubStore) Delete() error            { return errStub }

func (stubStore) Describe() Info {
	return Info{
		Backend:    BackendKeychain,
		Transport:  TransportDoor,
		Location:   "login Keychain, service eye-go",
		Protection: "none yet",
		Problem:    errStub.Error(),
	}
}
