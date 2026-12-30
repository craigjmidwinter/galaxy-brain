package cred

import "errors"

// noneStore is the stemd host: the eye reaches stemd over the unix socket and holds nothing.
type noneStore struct{}

// None is the stemd host's store. Describe().Transport is TransportUnix.
func None() Store { return noneStore{} }

var errStemdHost = errors.New("cred: the stemd host holds no credential (transport unix)")

func (noneStore) Put(string, []byte) error { return errStemdHost }

// Bearer returns nothing. The unix transport never asks.
func (noneStore) Bearer() ([]byte, error) { return nil, ErrNoCredential }

func (noneStore) Delete() error { return nil }

func (noneStore) Describe() Info {
	return Info{
		Backend:        BackendNone,
		Transport:      TransportUnix,
		Location:       "none",
		Protection:     "no credential: stemd's unix socket",
		ReadOnly:       true,
		ReadOnlyReason: "read-only by ruling: sends and answers need a paired device",
	}
}
