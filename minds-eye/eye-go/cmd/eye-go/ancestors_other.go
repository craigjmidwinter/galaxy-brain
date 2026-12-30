//go:build !linux

package main

// ancestors cannot be told on this platform: the self-session check is off (RO-07).
func ancestors() func(pid int) bool { return nil }
