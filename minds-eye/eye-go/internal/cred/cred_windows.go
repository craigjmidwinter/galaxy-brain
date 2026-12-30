package cred

import "fmt"

// A stub until EC-11 replaces this file: it stores and returns nothing.
type stubStore struct{}

var errStub = fmt.Errorf("cred: Windows Credential Manager store: %w (EC-11)", ErrNotBuilt)

func openOS(Options) (Store, error) { return stubStore{}, nil }

func (stubStore) Put(string, []byte) error { return errStub }
func (stubStore) Bearer() ([]byte, error)  { return nil, errStub }
func (stubStore) Delete() error            { return errStub }

func (stubStore) Describe() Info {
	return Info{
		Backend:    BackendCredMan,
		Transport:  TransportDoor,
		Location:   "Credential Manager, eye-go/<device>",
		Protection: "none yet",
		Problem:    errStub.Error(),
	}
}
